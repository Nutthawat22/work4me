"""Bounded workspace evidence and atomic native-run records."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from pipeline.opencode.policy import validate_workspace
from pipeline.project_context import IGNORED_DIRECTORIES


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".native-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(value, output, indent=2, ensure_ascii=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def snapshot(workspace: Path) -> dict[str, str]:
    """Refuse unbounded/unsafe input before validators or agents consume it.

    These limits intentionally fail explicitly, rather than silently omitting
    sources from a digest or leaving a validator to read an unbounded file.
    """
    validate_workspace(workspace)
    total = 0
    result = {}
    for current, directories, names in os.walk(workspace, followlinks=False):
        directories[:] = sorted(name for name in directories if name not in IGNORED_DIRECTORIES)
        for name in sorted(names):
            path = Path(current) / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Native workspace contains a non-regular or hard-linked source")
            if info.st_size > 2 * 1024 * 1024:
                raise ValueError("Native workspace file exceeds the 2 MiB static-only limit")
            total += info.st_size
            if total > 32 * 1024 * 1024:
                raise ValueError("Native workspace exceeds the 32 MiB static-only limit")
            with path.open("rb") as source:
                encoded = source.read(2 * 1024 * 1024 + 1)
            if len(encoded) > 2 * 1024 * 1024 or len(encoded) != info.st_size:
                raise ValueError("Native workspace changed while taking a source snapshot")
            result[path.relative_to(workspace).as_posix()] = hashlib.sha256(encoded).hexdigest()
    return result
