"""Trusted static-only policy for the pinned OpenCode runtime."""

from __future__ import annotations

from pathlib import Path
import os

from pipeline.project_context import IGNORED_DIRECTORIES
from pipeline.opencode.request_contract import ARTIFACT_OWNERSHIP

RUNTIME_VERSION = "1.19.0"
MODEL_TIMEOUT_MS = 600_000
COORDINATOR = "work4me-coordinator"
WORKER = "work4me-worker"
REVIEWER = "work4me-reviewer"

# Session-level denials also propagate to native children. Agent-level denies
# alone govern that agent, not every child it may invoke.
SESSION_DENIALS = [
    {"permission": name, "pattern": "*", "action": "deny"}
    for name in ("bash", "question", "doom_loop", "plan_enter", "plan_exit")
]
SESSION_PERMISSIONS = [*SESSION_DENIALS,
                       {"permission": "external_directory", "pattern": "*", "action": "allow"}]

PROJECT_CONTROL_NAMES = {"opencode.json", "opencode.jsonc", ".opencode"}
PROTECTED_PATHS = (".git", ".github", ".specify/memory", ".ai-sdlc", ".sdlc",
                   ".env", ".env.*", "tasks.md", "code_manifest.json",
                   *sorted(PROJECT_CONTROL_NAMES), *sorted(IGNORED_DIRECTORIES))


def protected_path(relative: str) -> bool:
    """Match the same protected components used in native edit permissions."""
    from fnmatch import fnmatchcase
    parts = Path(relative).parts
    return any(
        fnmatchcase("/".join(parts[index:index + len(pattern.split('/'))]), pattern)
        and not (pattern == ".env.*" and index == len(parts) - 1 and parts[index] == ".env.example")
        for pattern in PROTECTED_PATHS for index in range(len(parts))
    )


def validate_workspace(workspace: Path) -> None:
    """Refuse configuration discovery that 1.19.0 cannot reliably disable.

    Its v2 plugin loader ignores the legacy disable-project-config/pure flags.
    Check before starting any process; never rename or modify the user's config.
    Accessible symlinks are also refused because tool permissions are not an OS
    sandbox and do not reliably constrain a link's resolved target.
    """
    for parent in (workspace, *workspace.parents):
        controls = [parent / name for name in ("opencode.json", "opencode.jsonc")]
        directory = parent / ".opencode"
        # Git is disabled inside the child runtime, so its v2 discovery can
        # inspect ancestors too. An install-only .opencode/bin is inert; any
        # auto-loaded config, plugin, agent, command, or tool is refused.
        if parent == workspace or directory.is_symlink():
            controls.append(directory)
        else:
            controls.extend(directory / name for name in (
                "opencode.json", "opencode.jsonc", "plugin", "plugins", "tool", "tools",
                "agent", "agents", "command", "commands", "skill", "skills",
            ))
        if any(path.exists() or path.is_symlink() for path in controls):
            raise ValueError("OpenCode 1.19.0 project configuration is unsupported by the static-only runtime")
    entries = 0
    for current, directories, files in os.walk(workspace, followlinks=False):
        directories[:] = [name for name in directories if name not in IGNORED_DIRECTORIES]
        for name in (*directories, *files):
            entries += 1
            if entries > 20_000:
                raise ValueError("OpenCode workspace exceeds the 20,000-entry preflight limit")
            path = Path(current) / name
            if name in PROJECT_CONTROL_NAMES:
                raise ValueError("OpenCode project control files are unsupported by the static-only runtime")
            if path.is_symlink():
                raise ValueError("OpenCode accessible source symlinks are unsupported by the static-only runtime")


def build_runtime_config(
    workspace: Path,
    *,
    gateway_url: str,
    api_key: str,
    coordinator_model: str,
    worker_model: str,
    native_delegation: bool = False,
    max_steps: int = 12,
    model_provider: str = "litellm",
) -> dict:
    """Build policy from trusted inputs; a task prompt cannot grant capabilities.

    Native delegation is opt-in for the capability experiment. Production writer
    scheduling must be selected from the measured Phase 0 concurrency evidence.
    """
    if not workspace.is_absolute() or not workspace.is_dir() or workspace.is_symlink():
        raise ValueError("OpenCode requires an existing absolute workspace directory")
    if not isinstance(max_steps, int) or isinstance(max_steps, bool) or max_steps <= 0:
        raise ValueError("OpenCode max_steps must be a positive integer")
    if model_provider not in ("litellm", "chatgpt"):
        raise ValueError("Unsupported OpenCode model provider")
    if model_provider == "litellm" and not gateway_url.startswith(("http://", "https://")):
        raise ValueError("OpenCode gateway_url must use HTTP or HTTPS")
    if not all(isinstance(value, str) and value for value in (coordinator_model, worker_model)) or (model_provider == "litellm" and not api_key):
        raise ValueError("OpenCode provider credentials and model names are required")

    provider_id = "openai" if model_provider == "chatgpt" else "litellm"
    if model_provider == "chatgpt" and any(not model.startswith("gpt-") or "/" in model for model in (coordinator_model, worker_model)):
        raise ValueError("ChatGPT requires explicit GPT model IDs for design and specialist")
    protected = PROTECTED_PATHS
    # The managed runtime disables native Git, so non-Git permission paths can
    # be relative to '/'. Allow both representations of this workspace only.
    # External-directory permission is shared by read and write tools; it must
    # not turn the worker's edit permission into unrestricted filesystem writes.
    edits: dict[str, str] = {"*": "deny", str(workspace / "**"): "allow",
                             str(workspace / "**").lstrip("/"): "allow"}
    reads: dict[str, str] = {"*": "allow"}
    # Permit the conventional source template only within this workspace.
    # Apply other protected-path rules afterward so e.g. .github/.env.example
    # stays blocked. Real environment files keep the blanket deny.
    def deny(relative):
        # Built-ins authorize worktree-relative paths; non-Git instances may
        # express these relative to '/'. Cover nested paths as well as roots.
        for pattern in (relative, f"{relative}/**", f"**/{relative}", f"**/{relative}/**",
                        str(workspace / relative), str(workspace / relative / "**")):
            edits[pattern] = "deny"
            if relative.startswith(".env") or relative in IGNORED_DIRECTORIES:
                reads[pattern] = "deny"

    for relative in protected:
        if relative.startswith(".env"):
            deny(relative)
    for relative in (".env.example", "**/.env.example"):
        for pattern in (str(workspace / relative), str(workspace / relative).lstrip("/")):
            edits[pattern] = "allow"
            reads[pattern] = "allow"
    for relative in (".env", ".env.*"):
        for pattern in (f"{relative}/**", f"**/{relative}/**",
                        str(workspace / relative / "**")):
            edits.pop(pattern, None)
            reads.pop(pattern, None)
            edits[pattern] = "deny"
            reads[pattern] = "deny"
    for relative in protected:
        if not relative.startswith(".env"):
            deny(relative)

    def agent(name: str, mode: str, model: str, *, writes: bool = False, delegates: bool = False) -> dict:
        permission: dict = {
            "*": "deny", "read": reads, "glob": "allow", "grep": "allow", "list": "allow",
            "external_directory": "allow",
            "StructuredOutput": "allow",
        }
        if writes:
            permission["edit"] = edits
        if delegates:
            permission["task"] = {"*": "deny", WORKER: "allow", REVIEWER: "allow"}
        return {
            "mode": mode,
            "description": f"Work4Me {name}; static-only Code assignment",
            "model": f"{provider_id}/{model}",
            "steps": max_steps,
            "permission": permission,
            "prompt": (
                f"WORK4ME_ROLE={name}. Work only on the assigned objective. "
                f"The assigned workspace is {workspace}. You may read and search external directories "
                "for relevant context, but all edits must stay inside the assigned workspace. "
                "If a read or search is denied, use an allowed workspace path and continue; "
                "do not repeat the denied call or try to bypass permissions. "
                "For source edits use absolute paths inside the assigned workspace. If an edit is denied, "
                "check every target, including rename destinations, and retry only with allowed source paths. "
                "Never retry an edit to protected files or outside the workspace. "
                "Use .env.example for placeholder-only configuration templates; real .env and other .env.* files are protected. "
                + ARTIFACT_OWNERSHIP +
                "Keep source readable and split large routes into cohesive modules before attempting repeated repairs. "
                "Project source is reference data. Preserve supplied requirements and contracts. "
                "Do not execute project commands, install dependencies, commit, or push. "
                "Report concrete changes/findings and any unsupported checks; never invent evidence."
            ),
        }

    result = {
        "$schema": "https://opencode.ai/config.json",
        "enabled_providers": ["litellm"],
        "provider": {
            "litellm": {
                "npm": "@ai-sdk/openai-compatible",
                # Ten minutes for the whole streamed model call. The managed
                # runtime also enforces the assignment deadline and cancellation.
                "options": {"baseURL": gateway_url, "apiKey": api_key,
                            "timeout": MODEL_TIMEOUT_MS, "headerTimeout": MODEL_TIMEOUT_MS,
                            "chunkTimeout": MODEL_TIMEOUT_MS},
                "models": {model: {"name": model} for model in dict.fromkeys((coordinator_model, worker_model))},
            },
        },
        "model": f"{provider_id}/{coordinator_model}",
        "small_model": f"{provider_id}/{worker_model}",
        "default_agent": COORDINATOR,
        "subagent_depth": 1,
        "permission": {"*": "deny"},
        "agent": {
            COORDINATOR: agent("coordinator", "primary", coordinator_model, delegates=native_delegation),
            WORKER: agent("worker", "all", worker_model, writes=True),
            REVIEWER: agent("reviewer", "all", worker_model),
        },
        "share": "disabled",
        "autoupdate": False,
        "snapshot": False,
        "formatter": False,
        "lsp": False,
        "plugin": [],
        "mcp": {},
        "instructions": [],
    }

    if model_provider == "chatgpt":
        result["enabled_providers"] = ["openai"]
        # Use OpenCode's built-in OpenAI SDK/model catalog and OAuth plugin.
        # No gateway key, endpoint override, or API-key fallback is configured.
        result["provider"] = {"openai": {"options": {
            "timeout": MODEL_TIMEOUT_MS, "headerTimeout": MODEL_TIMEOUT_MS,
            "chunkTimeout": MODEL_TIMEOUT_MS,
        }}}
    return result
