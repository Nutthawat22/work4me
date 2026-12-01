"""Verify denied native edit targets without retaining patch or source contents."""

from __future__ import annotations

from pathlib import Path
import re
import stat

from pipeline.opencode.policy import protected_path


EDIT_TOOLS = frozenset({"edit", "write", "apply_patch"})


def edit_targets(tool: str, inputs: object) -> list[str] | None:
    if not isinstance(inputs, dict) or tool not in EDIT_TOOLS:
        return None
    if tool == "apply_patch":
        patch = inputs.get("patchText")
        if not isinstance(patch, str) or len(patch) > 2 * 1024 * 1024:
            return None
        lines = patch.strip().splitlines()
        if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
            return None
        targets = []
        for line in lines[1:-1]:
            match = re.fullmatch(r"\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)", line)
            if match:
                targets.append(match.group(1))
            elif line.startswith("*** ") and line != "*** End of File":
                return None
    else:
        targets = [inputs.get("filePath")]
    if not targets or len(targets) > 100 or any(
        not isinstance(target, str) or not target.strip() or len(target) > 1024
        or any(ord(character) < 32 for character in target) for target in targets
    ):
        return None
    return list(dict.fromkeys(targets))


def workspace_edit_allowed(targets: list[str] | None, workspace: Path) -> bool:
    if not targets:
        return False
    root = workspace.resolve()
    for target in targets:
        path = Path(target)
        if not path.is_absolute():
            path = root / path
        try:
            relative = path.relative_to(root)
            if not relative.parts or protected_path(relative.as_posix()):
                return False
            for candidate in (path, *path.parents):
                if candidate == root:
                    break
                if candidate.is_symlink():
                    return False
            canonical = path.resolve().relative_to(root)
            if not canonical.parts or protected_path(canonical.as_posix()):
                return False
            if path.exists():
                info = path.stat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return False
        except (OSError, ValueError, RuntimeError):
            return False
    return True
