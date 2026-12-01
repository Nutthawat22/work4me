"""Managed, bounded HTTP transport for a pinned headless OpenCode process."""

from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Iterator

from pipeline.opencode.auth import SubscriptionAuth

import requests
from urllib3.exceptions import ReadTimeoutError

from pipeline.opencode.policy import RUNTIME_VERSION, SESSION_PERMISSIONS, validate_workspace


_POLL_RETRY_DELAYS_S = (0.25, 0.75)
_TRANSIENT_HTTP_STATUS = {408, 429, 500, 502, 503, 504}


class OpenCodeError(RuntimeError):
    """A bounded runtime/transport failure, with no provider secrets in its text."""


class _TransientRequestError(OpenCodeError):
    """An incomplete response that can be retried for a session read."""


class OpenCodeRuntime:
    """One owned server per workspace. Never retry prompts on transport failure.

    The runtime provides capability restrictions, not an OS sandbox. Project
    commands remain disabled by the generated policy. Its state/config lives
    outside the target and ambient OpenCode/provider settings are not inherited.
    """

    def __init__(
        self,
        workspace: Path,
        config: dict,
        *,
        executable: str = "opencode",
        chatgpt_auth_file: str | None = None,
        startup_timeout_s: float = 60,
        request_timeout_s: float = 60,
        wall_timeout_s: float = 7200,
        shutdown_timeout_s: float = 5,
    ) -> None:
        for limit in (startup_timeout_s, request_timeout_s, wall_timeout_s, shutdown_timeout_s):
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 0 < limit < float("inf"):
                raise ValueError("OpenCode time limits must be finite positive numbers")
        if not workspace.is_absolute() or not workspace.is_dir() or workspace.is_symlink():
            raise ValueError("OpenCode workspace must be an existing absolute directory")
        self.workspace = workspace.resolve()
        self.config = json.loads(json.dumps(config))
        subscription = config.get("enabled_providers") == ["openai"]
        if subscription != (chatgpt_auth_file is not None):
            raise ValueError("OpenAI subscription runtime requires an explicit dedicated auth file")
        self._subscription_auth = SubscriptionAuth(chatgpt_auth_file, self.workspace) if subscription else None
        self.executable = executable
        self.startup_timeout_s = startup_timeout_s
        self.request_timeout_s = request_timeout_s
        self.wall_timeout_s = wall_timeout_s
        self.shutdown_timeout_s = shutdown_timeout_s
        self.process: subprocess.Popen | None = None
        self.base_url: str | None = None
        self.timed_out = False
        self._state: tempfile.TemporaryDirectory | None = None
        self._stop = threading.Event()
        self._listening = threading.Event()
        self._reader: threading.Thread | None = None
        self._watchdog: threading.Thread | None = None
        self._logs: deque[str] = deque(maxlen=200)
        self._close_lock = threading.RLock()
        self._http = requests.Session()
        self._http.trust_env = False
        self._http.auth = ("work4me", secrets.token_urlsafe(32))
        self._deadline = float("inf")

    def __enter__(self) -> OpenCodeRuntime:
        return self.start()

    def __exit__(self, *args) -> None:
        self.close()

    def start(self) -> OpenCodeRuntime:
        if self.process is not None or self._stop.is_set():
            raise OpenCodeError("An OpenCode runtime cannot be started twice")
        validate_workspace(self.workspace)
        binary = shutil.which(self.executable)
        if binary is None:
            raise OpenCodeError("OpenCode executable is unavailable")
        try:
            version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise OpenCodeError("Could not determine the OpenCode version") from error
        if version.stdout.strip() != RUNTIME_VERSION:
            raise OpenCodeError(f"OpenCode {RUNTIME_VERSION} is required")

        self._state = tempfile.TemporaryDirectory(prefix="work4me-opencode-")
        state = Path(self._state.name)
        if self._subscription_auth is not None:
            try:
                self._subscription_auth.attach(state / "data" / "opencode" / "auth.json")
            except BaseException:
                self.close()
                raise
        # Keep runtime secrets and the dedicated login store out of native reads.
        private_paths = [state]
        if self._subscription_auth is not None:
            private_paths.append(self._subscription_auth.path.resolve())
        for agent in self.config.get("agent", {}).values():
            reads = agent.get("permission", {}).get("read")
            if isinstance(reads, dict):
                for private in private_paths:
                    for pattern in (str(private), str(private / "**"), str(private).lstrip("/"), str(private / "**").lstrip("/")):
                        reads[pattern] = "deny"
        config_path = state / "runtime.json"
        config_path.write_text(json.dumps(self.config), encoding="utf-8")
        config_path.chmod(0o600)
        # Merely opening a Git worktree in 1.19.0 otherwise writes the common
        # repository's .git/opencode cache, outside the assigned Code tree.
        # Source agents need no Git access; the outer host owns Git delivery.
        private_bin = state / "bin"
        private_bin.mkdir(mode=0o700)
        git_guard = private_bin / "git"
        git_guard.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        git_guard.chmod(0o700)
        env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR") if name in os.environ}
        env.update({
            "PATH": str(private_bin) + os.pathsep + os.environ.get("PATH", os.defpath),
            "HOME": str(state / "home"),
            "XDG_CONFIG_HOME": str(state / "config"),
            "XDG_CACHE_HOME": str(state / "cache"),
            "XDG_DATA_HOME": str(state / "data"),
            "XDG_STATE_HOME": str(state / "state"),
            "OPENCODE_CONFIG_DIR": str(state / "trusted-config"),
            "OPENCODE_CONFIG": str(config_path),
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1",
            "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "0" if self._subscription_auth else "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_EXPERIMENTAL_DISABLE_FILEWATCHER": "1",
            "OPENCODE_PURE": "1",
            "OPENCODE_SERVER_USERNAME": self._http.auth[0],
            "OPENCODE_SERVER_PASSWORD": self._http.auth[1],
        })
        for name in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "OPENCODE_CONFIG_DIR"):
            Path(env[name]).mkdir(parents=True, mode=0o700, exist_ok=True)
        self._deadline = time.monotonic() + self.wall_timeout_s
        try:
            self.process = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("guard.py")), str(os.getpid()),
                 binary, "serve", "--pure", "--hostname", "127.0.0.1", "--port", "0"],
                cwd=self.workspace, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                bufsize=1, start_new_session=True,
            )
            self._reader = threading.Thread(target=self._read_logs, daemon=True, name="opencode-logs")
            self._reader.start()
            self._watchdog = threading.Thread(target=self._enforce_deadline, daemon=True, name="opencode-deadline")
            self._watchdog.start()
            end = min(self._deadline, time.monotonic() + self.startup_timeout_s)
            while not self._listening.wait(0.05):
                if self.process.poll() is not None or time.monotonic() >= end or self._stop.is_set():
                    raise OpenCodeError("Headless OpenCode failed to start within its deadline")
            health = self.request("GET", "/global/health")
            if not isinstance(health, dict) or health.get("healthy") is not True or health.get("version") != RUNTIME_VERSION:
                raise OpenCodeError("Headless OpenCode returned an unsupported health/version response")
            return self
        except BaseException:
            self.close()
            raise

    def _read_logs(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        for line in self.process.stdout:
            self._logs.append(line[:2000])
            match = re.search(r"opencode server listening on (http://127\.0\.0\.1:\d+)", line)
            if match:
                self.base_url = match.group(1)
                self._listening.set()

    def _enforce_deadline(self) -> None:
        if not self._stop.wait(max(0, self._deadline - time.monotonic())):
            self.timed_out = True
            self.close()

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0 or self._stop.is_set():
            raise OpenCodeError("OpenCode runtime is stopped or its deadline was exhausted")
        if not self.base_url or self.process is None or self.process.poll() is not None:
            raise OpenCodeError("OpenCode runtime is unavailable")
        return remaining

    def request(self, method: str, path: str, payload: dict | None = None, *, timeout_s: float | None = None):
        """Retry transient session reads. Callers reconcile ambiguous POST failures."""
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("OpenCode paths must be relative API paths")
        if isinstance(timeout_s, bool) or (timeout_s is not None and (
            not isinstance(timeout_s, (int, float)) or not 0 < timeout_s < float("inf")
        )):
            raise ValueError("OpenCode request timeout must be finite and positive")
        endpoint = path.split("?", 1)[0]
        is_poll = method == "GET" and (
            endpoint == "/session/status" or re.fullmatch(r"/session/[^/]+/message", endpoint)
        )
        delays = _POLL_RETRY_DELAYS_S if is_poll else ()
        timeout = self.request_timeout_s if timeout_s is None else timeout_s
        for attempt, delay in enumerate((*delays, None), 1):
            try:
                return self._request_once(method, path, payload, timeout)
            except _TransientRequestError as error:
                if not is_poll:
                    raise
                remaining = self._deadline - time.monotonic()
                if (delay is None or remaining <= delay or self.process.poll() is not None
                        or self._stop.wait(delay)):
                    count = "attempt" if attempt == 1 else "attempts"
                    raise OpenCodeError(f"{error} after {attempt} {count}") from error

    def _request_once(self, method: str, path: str, payload: dict | None, timeout_s: float):
        timeout = min(self._remaining(), timeout_s)
        operation = f"OpenCode {method} {path.split('?', 1)[0]}"
        try:
            with self._http.request(
                method, self.base_url + path, json=payload, params={"directory": str(self.workspace)},
                timeout=(min(5, timeout), timeout), stream=True,
                allow_redirects=False,
            ) as response:
                if not 200 <= response.status_code < 300:
                    error_type = _TransientRequestError if response.status_code in _TRANSIENT_HTTP_STATUS else OpenCodeError
                    raise error_type(f"{operation} returned HTTP {response.status_code}")
                if response.status_code == 204:
                    return None
                chunks = []
                size = 0
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > 8 * 1024 * 1024:
                        raise OpenCodeError("OpenCode API response exceeded the 8 MiB limit")
                    if time.monotonic() >= self._deadline:
                        raise OpenCodeError("OpenCode operation exhausted the run deadline")
                    chunks.append(chunk)
                try:
                    return json.loads(b"".join(chunks))
                except (json.JSONDecodeError, UnicodeDecodeError) as error:
                    raise _TransientRequestError(f"{operation} returned invalid JSON") from error
        except requests.Timeout as error:
            raise _TransientRequestError(f"{operation} timed out") from error
        except requests.ConnectionError as error:
            # Requests wraps a read timeout during response streaming as a connection error.
            read_timeout = error.args and isinstance(error.args[0], ReadTimeoutError)
            detail = "timed out reading the response" if read_timeout else "could not complete the connection"
            raise _TransientRequestError(f"{operation} {detail}") from error
        except (requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError) as error:
            raise _TransientRequestError(f"{operation} returned an incomplete or unreadable response body") from error
        except requests.RequestException as error:
            raise OpenCodeError(f"{operation} failed to complete the HTTP request") from error

    def events(self, stop: threading.Event) -> Iterator[dict]:
        """Read bounded SSE frames; GET reconnection never replays a prompt."""
        self._remaining()
        try:
            with self._http.get(
                self.base_url + "/event", params={"directory": str(self.workspace)},
                timeout=(5, min(5, self._remaining())), stream=True,
                allow_redirects=False,
            ) as response:
                response.raise_for_status()
                frame: list[str] = []
                size = 0
                for encoded in response.iter_lines(chunk_size=1):
                    if stop.is_set() or self._stop.is_set():
                        return
                    line = encoded.decode("utf-8")
                    size += len(encoded)
                    if size > 1024 * 1024:
                        raise OpenCodeError("OpenCode event exceeded the 1 MiB limit")
                    if not line:
                        if frame:
                            value = json.loads("\n".join(frame))
                            if not isinstance(value, dict):
                                raise OpenCodeError("OpenCode event is not an object")
                            yield value
                        frame, size = [], 0
                    elif line.startswith("data:"):
                        frame.append(line[5:].lstrip())
        except (requests.RequestException, ValueError) as error:
            if not stop.is_set() and not self._stop.is_set():
                raise OpenCodeError("OpenCode event stream was interrupted") from error

    def create_session(self, title: str) -> str:
        session = self.request("POST", "/session", {"title": title, "permission": SESSION_PERMISSIONS})
        if not isinstance(session, dict) or not isinstance(session.get("id"), str):
            raise OpenCodeError("OpenCode did not return a session id")
        return session["id"]

    def prompt(self, session_id: str, text: str, *, agent: str, asynchronous: bool = False):
        suffix = "prompt_async" if asynchronous else "message"
        return self.request("POST", f"/session/{session_id}/{suffix}", {
            "agent": agent, "parts": [{"type": "text", "text": text}],
        })

    def abort(self, session_id: str) -> None:
        if self.request("POST", f"/session/{session_id}/abort") is not True:
            raise OpenCodeError("OpenCode did not acknowledge session cancellation")

    def close(self) -> None:
        with self._close_lock:
            self._stop.set()
            if self.process is not None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    self.process.wait(timeout=self.shutdown_timeout_s)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(self.process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    self.process.wait(timeout=self.shutdown_timeout_s)
                if self._reader is not None:
                    self._reader.join(timeout=1)
                if self.process.stdout is not None:
                    self.process.stdout.close()
            self._http.close()
            if self._state is not None:
                self._state.cleanup()
                self._state = None
            if self._subscription_auth is not None:
                self._subscription_auth.close()
