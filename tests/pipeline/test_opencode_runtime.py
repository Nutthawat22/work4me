"""Transport and policy regressions without a model or OpenCode dependency."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

from pipeline.opencode.policy import WORKER, build_runtime_config, protected_path, validate_workspace
from pipeline.opencode.runtime import OpenCodeError, OpenCodeRuntime


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    return root


def config(project):
    return build_runtime_config(project, gateway_url="https://gateway.example.test/v1",
                                api_key="test-only-private-key", coordinator_model="coordinator-model",
                                worker_model="worker-model")


def test_model_generation_has_a_ten_minute_total_timeout(project):
    options = config(project)["provider"]["litellm"]["options"]
    assert all(options[key] == 600_000 for key in ("timeout", "headerTimeout", "chunkTimeout"))


@pytest.mark.parametrize("relative,allowed", [
    (".env.example", True), ("config/.env.example", True), ("Dockerfile", True),
    (".env", False), (".env.local", False), (".env.production", False),
    (".env.example.local", False), (".github/.env.example", False),
    (".env.production/.env.example", False), (".env.example/nested/.env.example", False),
    ("node_modules/.env.example", False), ("../outside/.env.example", False),
])
def test_environment_example_permission_preserves_secret_and_control_guards(project, relative, allowed):
    from fnmatch import fnmatchcase
    permissions = config(project)["agent"][WORKER]["permission"]
    for target in (str((project / relative).resolve()), str((project / relative).resolve()).lstrip("/")):
        matches = [action for pattern, action in permissions["edit"].items() if fnmatchcase(target, pattern)]
        assert matches[-1] == ("allow" if allowed else "deny")
    if not relative.startswith("../"):
        assert protected_path(relative) is not allowed


@pytest.mark.parametrize("relative,allowed", [
    (".env.example", True), ("config/.env.example", True),
    (".env", False), (".env.local", False), (".env.example.local", False),
    ("../outside/.env.example", False),
])
def test_environment_read_permission_is_limited_to_workspace_examples(project, relative, allowed):
    from fnmatch import fnmatchcase
    reads = config(project)["agent"][WORKER]["permission"]["read"]
    target = str((project / relative).resolve())
    assert [action for pattern, action in reads.items() if fnmatchcase(target, pattern)][-1] == (
        "allow" if allowed else "deny")


def test_external_directory_permission_is_granted_when_creating_sessions(monkeypatch, project):
    runtime = OpenCodeRuntime(project, config(project))
    calls = []

    def request(method, path, payload):
        calls.append((method, path, payload))
        return {"id": "ses_external"}

    monkeypatch.setattr(runtime, "request", request)
    assert runtime.create_session("External context") == "ses_external"
    method, path, payload = calls.pop()
    assert (method, path) == ("POST", "/session")
    rules = {rule["permission"]: rule["action"] for rule in payload["permission"]}
    assert rules["external_directory"] == "allow"
    assert all(rules[name] == "deny" for name in ("bash", "question", "doom_loop"))
    assert all(agent["permission"]["external_directory"] == "allow"
               for agent in runtime.config["agent"].values())


@pytest.mark.parametrize("name", ["opencode.json", "opencode.jsonc", ".opencode/tools/unsafe.ts", "src/opencode.json"])
def test_project_configuration_is_refused_before_any_process(monkeypatch, project, name):
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("untrusted project configuration")

    def forbidden(*args, **kwargs):
        raise AssertionError("configuration must be refused before executable discovery")

    monkeypatch.setattr(subprocess, "run", forbidden)
    runtime = OpenCodeRuntime(project, config(project))
    with pytest.raises(ValueError, match="project (configuration|control files)"):
        runtime.start()
    assert runtime.process is None
    assert path.read_text() == "untrusted project configuration"


def test_ancestor_configuration_and_accessible_source_links_are_refused(project):
    parent_config = project.parent / "opencode.json"
    parent_config.write_text("{}")
    with pytest.raises(ValueError, match="project configuration"):
        validate_workspace(project)
    parent_config.unlink()
    outside = project.parent / "outside.py"
    outside.write_text("private = True\n")
    (project / "linked.py").symlink_to(outside)
    with pytest.raises(ValueError, match="source symlinks"):
        validate_workspace(project)
    assert outside.read_text() == "private = True\n"


@pytest.fixture
def owned_server(monkeypatch):
    state = {"requests": [], "responses": {}, "environment": None, "version": "1.19.0", "terminated": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            path = self.path.split("?")[0]
            state["requests"].append((self.command, path))
            if self.command == "POST":
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status, body, content_type = 200, b"{}", "application/json"
            responses = state["responses"].get((self.command, path))
            if responses:
                status, body = responses.pop(0)
            elif path == "/global/health":
                body = json.dumps({"healthy": True, "version": "1.19.0"}).encode()
            elif path == "/slow":
                time.sleep(0.15)
            elif path == "/failure":
                status = 503
            elif path == "/invalid":
                body = b"not json"
            elif path == "/large":
                body = b"x" * (8 * 1024 * 1024 + 1)
            elif path == "/event":
                body = b'data: {"type":\ndata: "server.connected"}\n\ndata: {"type":"session.updated"}\n\n'
                content_type = "text/event-stream"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_POST = handle_request

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()

    class Process:
        pid = 424242

        def __init__(self, argv, **kwargs):
            assert argv[0] == sys.executable
            assert Path(argv[1]).name == "guard.py"
            assert argv[2:4] == [str(os.getpid()), "/test/opencode"]
            assert argv[4:] == ["serve", "--pure", "--hostname", "127.0.0.1", "--port", "0"]
            assert kwargs["start_new_session"] is True
            state["environment"] = kwargs["env"]
            self.stdout = io.StringIO(f"opencode server listening on http://127.0.0.1:{server.server_port}\n")
            self.returncode = None
            state["process"] = self

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            return self.returncode

    def version(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=state["version"] + "\n")

    def terminate(pid, sig):
        assert pid == Process.pid
        state["terminated"].append(sig)
        state["process"].returncode = -sig

    monkeypatch.setattr("pipeline.opencode.runtime.shutil.which", lambda name: "/test/opencode")
    monkeypatch.setattr(subprocess, "run", version)
    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(os, "killpg", terminate)
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


def test_runtime_does_not_inherit_ambient_provider_or_plugin_configuration(monkeypatch, owned_server, project):
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", '{"permission":"allow"}')
    monkeypatch.setenv("OPENCODE_EXPERIMENTAL", "1")
    monkeypatch.setenv("UNRELATED_API_KEY", "ambient-credential")
    original_home = os.environ["HOME"]
    with OpenCodeRuntime(project, config(project)) as runtime:
        env = owned_server["environment"]
        assert "UNRELATED_API_KEY" not in env
        assert "OPENCODE_CONFIG_CONTENT" not in env
        assert "OPENCODE_EXPERIMENTAL" not in env
        assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
        assert env["OPENCODE_PURE"] == "1"
        assert env["HOME"] != original_home
        assert os.environ["HOME"] == original_home
        path = Path(env["OPENCODE_CONFIG"])
        assert path.stat().st_mode & 0o777 == 0o600
        assert json.loads(path.read_text())["provider"]["litellm"]["options"]["apiKey"] == "test-only-private-key"
        assert runtime.base_url.startswith("http://127.0.0.1:")
        shim = Path(env["PATH"].split(os.pathsep)[0]) / "git"
        assert shim.read_text() == "#!/bin/sh\nexit 1\n"
        assert shim.stat().st_mode & 0o777 == 0o700
    assert not path.exists()
    assert owned_server["terminated"] == [signal.SIGTERM]
    assert runtime.process.poll() is not None


def test_inert_ancestor_install_directory_does_not_load_controls(project):
    directory = project.parent / ".opencode"
    (directory / "bin").mkdir(parents=True)
    validate_workspace(project)
    (directory / "tools").mkdir()
    with pytest.raises(ValueError, match="project configuration"):
        validate_workspace(project)


def test_unsupported_version_never_starts_server(owned_server, project):
    owned_server["version"] = "1.20.0"
    with pytest.raises(OpenCodeError, match="1.19.0 is required"):
        OpenCodeRuntime(project, config(project)).start()
    assert owned_server["environment"] is None


@pytest.mark.parametrize("path", ["/failure", "/invalid", "/slow"])
def test_failed_or_ambiguous_post_is_never_retried(owned_server, project, path):
    with OpenCodeRuntime(project, config(project)) as runtime:
        with pytest.raises(OpenCodeError):
            runtime.request("POST", path, {"operation": "one prompt"}, timeout_s=0.03)
    assert owned_server["requests"].count(("POST", path)) == 1


def test_session_poll_recovers_without_reposting_prompt(owned_server, project):
    prompt = ("POST", "/session/ses_test/prompt_async")
    messages = ("GET", "/session/ses_test/message")
    status = ("GET", "/session/status")
    owned_server["responses"][messages] = [(200, b"truncated JSON"), (200, b'[{"info":{"id":"msg_test"}}]')]
    owned_server["responses"][status] = [(503, b"busy"), (200, b'{"ses_test":{"type":"busy"}}')]

    with OpenCodeRuntime(project, config(project)) as runtime:
        runtime.request(*prompt, {"messageID": "msg_test"})
        assert runtime.request(*messages) == [{"info": {"id": "msg_test"}}]
        assert runtime.request(*status) == {"ses_test": {"type": "busy"}}
    assert owned_server["requests"][1:] == [prompt, messages, messages, status, status]


@pytest.mark.parametrize(("code", "expected", "count"), [
    (200, "returned invalid JSON after 3 attempts", 3),
    (503, "returned HTTP 503 after 3 attempts", 3),
    (401, "returned HTTP 401", 1),
])
def test_session_poll_reports_safe_failure(owned_server, project, code, expected, count):
    poll = ("GET", "/session/ses_test/message")
    secret = b"private response content"
    owned_server["responses"][poll] = [(code, secret)] * 4
    with OpenCodeRuntime(project, config(project)) as runtime:
        with pytest.raises(OpenCodeError, match=expected) as error:
            runtime.request(*poll)
    assert secret.decode() not in str(error.value)
    assert owned_server["requests"].count(poll) == count


def test_session_poll_does_not_retry_past_run_deadline(owned_server, project, monkeypatch):
    poll = ("GET", "/session/status")
    owned_server["responses"][poll] = [(503, b"busy")]
    monkeypatch.setattr("pipeline.opencode.runtime._POLL_RETRY_DELAYS_S", (120,))
    with OpenCodeRuntime(project, config(project), wall_timeout_s=60) as runtime:
        with pytest.raises(OpenCodeError, match="HTTP 503 after 1 attempt"):
            runtime.request(*poll)
    assert owned_server["requests"].count(poll) == 1


def test_response_limit_and_api_path_validation(owned_server, project):
    with OpenCodeRuntime(project, config(project)) as runtime:
        with pytest.raises(OpenCodeError, match="8 MiB"):
            runtime.request("GET", "/large")
        for path in ("https://outside.example/path", "//outside.example/path"):
            with pytest.raises(ValueError, match="relative API paths"):
                runtime.request("GET", path)
        for value in (0, -1, True, "infinite", float("nan")):
            with pytest.raises(ValueError, match="finite and positive"):
                runtime.request("GET", "/session", timeout_s=value)


def test_sse_multiline_frames_are_decoded_without_model_calls(owned_server, project):
    with OpenCodeRuntime(project, config(project)) as runtime:
        assert list(runtime.events(threading.Event())) == [
            {"type": "server.connected"}, {"type": "session.updated"},
        ]


def test_wall_deadline_terminates_the_owned_process(owned_server, project):
    runtime = OpenCodeRuntime(project, config(project), wall_timeout_s=0.1)
    with runtime:
        runtime._watchdog.join(timeout=1)
        assert runtime.timed_out
        assert runtime.process.poll() is not None
        with pytest.raises(OpenCodeError, match="stopped|deadline"):
            runtime.request("GET", "/session")


@pytest.mark.parametrize("limit", [0, -1, True, float("inf"), float("nan")])
def test_unbounded_or_invalid_runtime_deadlines_are_rejected(project, limit):
    with pytest.raises(ValueError, match="finite positive"):
        OpenCodeRuntime(project, config(project), wall_timeout_s=limit)


def test_lifetime_guard_stops_native_descendants_when_outer_parent_dies():
    guard = str(Path(__file__).resolve().parents[2] / "src/pipeline/opencode/guard.py")
    # The disposable outer process dies without cleanup, exactly as a killed
    # ACP server can. The guard must independently stop its native child.
    descendant_code = "import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('descendant:'+str(os.getpid()),flush=True); time.sleep(20)"
    native_code = (
        "import os,subprocess,sys,time; "
        f"subprocess.Popen([sys.executable,'-c',{descendant_code!r}]); "
        "print('native:'+str(os.getpid()),flush=True); time.sleep(20)"
    )
    outer_code = (
        "import os,subprocess,sys,time; "
        "p=subprocess.Popen([sys.executable,sys.argv[1],str(os.getpid()),sys.executable,'-c',sys.argv[2]],start_new_session=True); "
        "print('guard:'+str(p.pid),flush=True); time.sleep(20)"
    )
    outer = subprocess.Popen([sys.executable, "-c", outer_code, guard, native_code],
                             stdout=subprocess.PIPE, text=True)
    group_id = child_id = None

    def alive(pid):
        try:
            return Path(f"/proc/{pid}/stat").read_text().split(")", 1)[1].strip().split()[0] != "Z"
        except FileNotFoundError:
            return False

    try:
        identities = dict(line.strip().split(":", 1) for line in (outer.stdout.readline() for _ in range(3)))
        group_id, child_id, descendant_id = (int(identities[key]) for key in ("guard", "native", "descendant"))
        outer.kill()
        outer.wait(timeout=2)
        end = time.monotonic() + 4
        while any(alive(pid) for pid in (group_id, child_id, descendant_id)) and time.monotonic() < end:
            time.sleep(.05)
        assert not any(alive(pid) for pid in (group_id, child_id, descendant_id))
    finally:
        outer.kill() if outer.poll() is None else None
        outer.wait(timeout=2)
        if group_id is not None:
            try:
                os.killpg(group_id, signal.SIGKILL)
            except ProcessLookupError:
                pass
        outer.stdout.close()


def subscription_config(project):
    return build_runtime_config(project, gateway_url="", api_key="",
                                coordinator_model="gpt-5.4", worker_model="gpt-5.4",
                                model_provider="chatgpt")


def write_oauth(path):
    data = {"openai": {"type": "oauth", "access": "fixture-access-private",
                       "refresh": "fixture-refresh-private", "expires": 4_000_000_000_000}}
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return data


def test_subscription_uses_native_openai_without_gateway_credentials(project):
    cfg = subscription_config(project)
    assert cfg["enabled_providers"] == ["openai"]
    assert set(cfg["provider"]) == {"openai"}
    assert "apiKey" not in cfg["provider"]["openai"]["options"]
    assert "baseURL" not in cfg["provider"]["openai"]["options"]
    assert cfg["model"] == "openai/gpt-5.4"
    assert all(agent["model"] == "openai/gpt-5.4" for agent in cfg["agent"].values())


def test_subscription_link_persists_native_refresh_and_cleanup_preserves_login(project, owned_server):
    path = project.parent / "auth.json"
    data = write_oauth(path)
    cfg = subscription_config(project)
    with OpenCodeRuntime(project, cfg, chatgpt_auth_file=str(path)) as runtime:
        env = owned_server["environment"]
        assert env["OPENCODE_DISABLE_DEFAULT_PLUGINS"] == "0"
        assert env["OPENCODE_PURE"] == "1"
        target = Path(env["XDG_DATA_HOME"]) / "opencode/auth.json"
        assert target.is_symlink()
        assert json.loads(target.read_text()) == data
        data["openai"]["refresh"] = "rotated-refresh-private"
        target.write_text(json.dumps(data))
        assert json.loads(path.read_text()) == data
        assert "rotated-refresh-private" in runtime._subscription_auth.secrets()
        assert runtime.config["agent"]["work4me-worker"]["permission"]["read"][str(path)] == "deny"
        assert "rotated-refresh-private" not in json.dumps(runtime.config)
    assert not target.exists()
    assert json.loads(path.read_text()) == data
    assert str(path) not in cfg["agent"]["work4me-worker"]["permission"]["read"]
    # The lease is released; a following assignment can reuse the login.
    with OpenCodeRuntime(project, cfg, chatgpt_auth_file=str(path)):
        pass


@pytest.mark.parametrize("failure", ["missing", "api", "mixed", "public", "link", "workspace", "invalid"])
def test_subscription_auth_fails_closed_before_start(project, owned_server, failure):
    path = project.parent / "auth.json"
    data = write_oauth(path)
    if failure == "missing":
        path.unlink()
    elif failure == "api":
        path.write_text(json.dumps({"openai": {"type": "api", "key": "private-key"}}))
    elif failure == "mixed":
        data["other"] = {"type": "api", "key": "other-private"}
        path.write_text(json.dumps(data))
    elif failure == "public":
        path.chmod(0o644)
    elif failure == "link":
        link = path.with_name("linked-auth.json")
        link.symlink_to(path)
        path = link
    elif failure == "workspace":
        path = project / "auth.json"
        write_oauth(path)
    elif failure == "invalid":
        path.write_text("invalid private text")
    with pytest.raises(ValueError) as error:
        with OpenCodeRuntime(project, subscription_config(project), chatgpt_auth_file=str(path)):
            pytest.fail("Invalid login cannot start a server")
    assert "private-key" not in str(error.value)
    assert "private text" not in str(error.value)
    assert owned_server["environment"] is None


def test_subscription_store_cannot_be_used_by_two_assignments(project, owned_server):
    path = project.parent / "auth.json"
    write_oauth(path)
    cfg = subscription_config(project)
    with OpenCodeRuntime(project, cfg, chatgpt_auth_file=str(path)):
        with pytest.raises(ValueError, match="already in use"):
            with OpenCodeRuntime(project, cfg, chatgpt_auth_file=str(path)):
                pytest.fail("Concurrent refresh must be refused")
