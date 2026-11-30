"""Explicit, dedicated OpenCode OAuth store; never borrow Codex credentials."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import stat

from pipeline.user_home import expand_real_home


def read_subscription_auth(path: Path) -> dict:
    """Validate without including credential values in errors."""
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError
        if info.st_size > 64 * 1024:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) != {"openai"}:
            raise ValueError
        auth = data["openai"]
        if not isinstance(auth, dict) or auth.get("type") != "oauth":
            raise ValueError
        if not all(isinstance(auth.get(key), str) and auth[key] for key in ("access", "refresh")):
            raise ValueError
        expires = auth.get("expires")
        if isinstance(expires, bool) or not isinstance(expires, int) or expires < 0:
            raise ValueError
        if "accountId" in auth and not isinstance(auth["accountId"], str):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError):
        raise ValueError("ChatGPT requires a private, owned, regular OpenCode auth file containing only openai OAuth; run the dedicated subscription login") from None


class SubscriptionAuth:
    """Lease a dedicated store and link it so native token refresh persists immediately.

    Native session/config state stays temporary. OpenCode 1.19 writes auth through
    the link. The stable sibling lock serializes this app's runs using the store.
    """

    def __init__(self, path: str, workspace: Path):
        self.path = expand_real_home(path)
        if not self.path.is_absolute() or self.path.is_relative_to(workspace):
            raise ValueError("ChatGPT auth file must be absolute and outside the assigned workspace")
        if self.path.resolve().is_relative_to(workspace.resolve()):
            raise ValueError("ChatGPT auth file must be outside the assigned workspace")
        self._lock = None
        self._private_values: set[str] = set()

    def attach(self, target: Path) -> None:
        try:
            descriptor = os.open(str(self.path) + ".work4me.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            self._lock = os.fdopen(descriptor, "r+")
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.secrets()
            read_subscription_auth(self.path)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.symlink_to(self.path)
        except BlockingIOError:
            self.close()
            raise ValueError("ChatGPT subscription auth is already in use by another Work4Me run") from None
        except BaseException:
            self.close()
            raise

    def secrets(self) -> list[str]:
        try:
            auth = read_subscription_auth(self.path)["openai"]
            self._private_values.update(auth[key] for key in ("access", "refresh", "accountId") if auth.get(key))
            return list(self._private_values)
        except ValueError:
            return list(self._private_values)

    def close(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None
