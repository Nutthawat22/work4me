"""Explicit, bounded settings for the experimental native executor."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields


@dataclass(frozen=True)
class OpenCodeSettings:
    executable: str = "opencode"
    model_provider: str = "litellm"
    chatgpt_auth_file: str | None = None
    wall_timeout_s: int = 7200
    startup_timeout_s: int = 60
    request_timeout_s: int = 60
    max_steps: int = 40
    max_session_rollovers: int = 2
    max_report_repairs: int = 1
    max_review_clarifications: int = 1
    max_tasks: int = 12
    max_worker_attempts: int = 3
    max_sessions: int = 30
    max_operations: int = 96
    max_coordinator_turns: int = 3

    @classmethod
    def load(cls, values: object = None) -> OpenCodeSettings:
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise ValueError("pipeline.opencode must be an object")
        unknown = set(values) - {field.name for field in fields(cls)}
        if unknown:
            raise ValueError("Unsupported pipeline.opencode settings: " + ", ".join(sorted(unknown)))
        limits = {
            "wall_timeout_s": (1, 14400), "startup_timeout_s": (1, 120),
            "request_timeout_s": (1, 120), "max_steps": (1, 200),
            "max_session_rollovers": (0, 5),
            "max_report_repairs": (0, 2), "max_review_clarifications": (0, 2),
            "max_tasks": (1, 100), "max_worker_attempts": (1, 10),
            "max_sessions": (3, 300), "max_operations": (1, 1000),
            "max_coordinator_turns": (1, 10),
        }
        settings = cls(**values)
        for name, (minimum, maximum) in limits.items():
            value = getattr(settings, name)
            if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
                raise ValueError(f"pipeline.opencode.{name} must be an integer from {minimum} to {maximum}")
        if not isinstance(settings.executable, str) or not settings.executable.strip():
            raise ValueError("pipeline.opencode.executable must be a non-empty executable path/name")
        if settings.model_provider not in ("litellm", "chatgpt"):
            raise ValueError("pipeline.opencode.model_provider must be litellm or chatgpt")
        if settings.model_provider == "chatgpt":
            from pathlib import Path
            if not isinstance(settings.chatgpt_auth_file, str) or not Path(settings.chatgpt_auth_file).expanduser().is_absolute():
                raise ValueError("pipeline.opencode.chatgpt_auth_file must be an absolute dedicated OpenCode OAuth file")
        elif settings.chatgpt_auth_file is not None:
            raise ValueError("chatgpt_auth_file requires model_provider=chatgpt")
        return settings

    def public(self) -> dict:
        return asdict(self)


def selected_executor(config: dict) -> str:
    executor = config.get("pipeline", {}).get("executor", "legacy")
    if executor not in ("legacy", "opencode_agent"):
        raise ValueError("pipeline.executor must be legacy or opencode_agent")
    return executor
