"""Small Git helpers for committing a passed native run, one commit per task.

Every call is `git -C <project>` without a shell. Hooks stay on. Nothing here
pushes, switches branch, amends, resets, stashes or changes Git config. When Git
has no author or committer identity, one commit call uses work4me's in its env.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess

DEADLINE_MARGIN_S = 120
FALLBACK_NAME = "work4me"
FALLBACK_EMAIL = "work4me@localhost"


class GitDeliveryError(Exception):
    """A Git command failed or the project is not in the expected state."""


def _git(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            ["git", "--literal-pathspecs", "-C", str(root), *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitDeliveryError(f"git {args[0]} could not run: {type(error).__name__}") from error
    return result


def _checked(root: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = _git(root, *args, env=env)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-2000:]
        raise GitDeliveryError(f"git {args[0]} failed ({result.returncode}): {detail}")
    return result.stdout


def current_branch(root: Path) -> str:
    return _checked(root, "branch", "--show-current").strip()


def _identity_env(root: Path) -> dict[str, str] | None:
    """None when Git knows who commits (env or config wins); else env with work4me's identity."""
    missing = [role for role in ("AUTHOR", "COMMITTER") if _git(root, "var", f"GIT_{role}_IDENT").returncode != 0]
    if not missing:
        return None
    env = dict(os.environ)
    for role in missing:
        env[f"GIT_{role}_NAME"], env[f"GIT_{role}_EMAIL"] = FALLBACK_NAME, FALLBACK_EMAIL
    return env


def commit_paths(root: Path, paths: list[str], message: str) -> str | None:
    """Stage and commit only `paths`; return the new sha, or None when nothing changed."""
    if not paths:
        return None
    # Tracked paths (also deleted ones) and untracked, not ignored paths.
    known = [path for path in _checked(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                                       "--", *paths).split("\0") if path]
    if not known:
        return None
    _checked(root, "add", "-A", "--", *known)
    staged = _git(root, "diff", "--cached", "--quiet", "--", *known)
    if staged.returncode == 0:
        return None
    if staged.returncode != 1:
        raise GitDeliveryError(f"git diff failed ({staged.returncode}): {staged.stderr.strip()[-2000:]}")
    _checked(root, "commit", "-m", message, "--", *known, env=_identity_env(root))
    return _checked(root, "rev-parse", "HEAD").strip()


def head(root: Path) -> str | None:
    try:
        return _checked(root, "rev-parse", "HEAD").strip()
    except GitDeliveryError:
        return None


def uncommitted(root: Path) -> bool | None:
    """True when `git status --porcelain` lists anything; ignored files do not count."""
    try:
        return bool(_checked(root, "status", "--porcelain").strip())
    except GitDeliveryError:
        return None


def dirty_paths(root: Path) -> list[str]:
    """Paths `git status --porcelain` lists (ignored files do not count); raises GitDeliveryError."""
    fields = _checked(root, "status", "--porcelain", "-z").split("\0")
    paths: list[str] = []
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if {"R", "C"} & set(entry[:2]):
            index += 1  # -z puts a rename's or copy's source path in the next field
    return paths


def parse_deadline(value: str) -> datetime:
    """ISO 8601 with an offset or `Z`; raises ValueError otherwise."""
    if not isinstance(value, str):
        raise ValueError("must be an ISO 8601 string")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("must carry an offset or Z")
    return parsed.astimezone(timezone.utc)
