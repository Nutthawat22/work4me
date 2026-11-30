"""The user's real home directory, even when the process HOME is overridden."""

from __future__ import annotations

import os
from pathlib import Path
import pwd


def real_home() -> Path:
    """Home from the password database for the current user id; Path.home() on error."""
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        return Path.home()


def expand_real_home(path: str) -> Path:
    """Expand a leading ``~`` against real_home(); other ``~user`` forms as usual."""
    if path == "~" or path.startswith("~/"):
        return real_home() / path[2:]
    return Path(path).expanduser()
