"""
src/pipeline/config_validation.py

Validates a loaded config dict against the shape required by the
pipeline (see config.example.json). Keeps load_config() in runner.py
free of validation logic — this module is the single place that knows
what keys/types every part of the pipeline actually reads.
"""

from pathlib import Path


VALID_PROVIDERS = {"acp"}

REQUIRED_TOP_LEVEL: dict[str, type] = {
    "litellm_url": str,
    "litellm_key": str,
    "models": dict,
    "pipeline": dict,
    "languages": dict,
}

REQUIRED_MODEL_KEYS: tuple = ("design", "specialist")

REQUIRED_MODEL_ENTRY_KEYS: dict[str, type] = {
    "model": str,
    "provider": str,
}

REQUIRED_PIPELINE_KEYS: dict[str, type] = {
    "max_retries": int,
    "runs_dir": str,
    "output_dir": str,
    "tests_dir": str,
}

# Keys that MAY be present under pipeline.* but are not required -- if
# present, their type is still validated (same style as
# REQUIRED_PIPELINE_KEYS); if absent, no error is raised. See
# src/pipeline/acp_content.py's DEFAULT_MAX_PROMPT_CONTENT_CHARS for the
# default a caller should use when this key is omitted.
OPTIONAL_PIPELINE_KEYS: dict[str, type] = {
    "max_prompt_content_chars": int,
    "typescript_node": str,
}

REQUIRED_LANGUAGE_KEYS: dict[str, tuple] = {
    "file_extension": (str, list),
    "test_framework_name": (str,),
}

# Legacy/configured commands are copied into external-testing handoffs only;
# static validation never executes these commands. The other two fields are
# accepted for compatibility with existing configs and otherwise ignored.
OPTIONAL_LANGUAGE_KEYS: dict[str, tuple] = {
    "test_command": (list,),
    "test_file_patterns": (list,),
    "result_format": (str,),
}


def _article(t: type) -> str:
    return "an" if t.__name__[0].lower() in "aeiou" else "a"


def _type_name(t: type) -> str:
    return t.__name__


def validate_config(config: dict) -> list[str]:
    """
    Validate config against the required shape read by src/pipeline/*.py and
    src/specialists/*.py.

    Returns a list of human-readable error strings; empty list means the
    config is valid. Does not raise — callers decide how to surface
    errors (see main() in src/pipeline/runner.py).
    """
    errors: list[str] = []

    if not isinstance(config, dict):
        return [f"Config root must be a JSON object, got {type(config).__name__}"]

    native_cfg = config.get("pipeline", {})
    subscription = (isinstance(native_cfg, dict) and native_cfg.get("executor") == "opencode_agent"
                    and isinstance(native_cfg.get("opencode"), dict)
                    and native_cfg["opencode"].get("model_provider") == "chatgpt")
    for key, expected_type in REQUIRED_TOP_LEVEL.items():
        if subscription and key in ("litellm_url", "litellm_key") and key not in config:
            continue
        if key not in config:
            errors.append(f"Missing required key: {key}")
        elif not isinstance(config[key], expected_type):
            errors.append(
                f"{key} must be {_article(expected_type)} {_type_name(expected_type)}, "
                f"got {type(config[key]).__name__}"
            )

    # models.*
    models = config.get("models")
    if isinstance(models, dict):
        for key in REQUIRED_MODEL_KEYS:
            if key not in models:
                errors.append(f"Missing required key: models.{key}")
                continue

            model_entry = models[key]
            if not isinstance(model_entry, dict):
                errors.append(
                    f"models.{key} must be an object, got {type(model_entry).__name__}"
                )
                continue

            for entry_key, expected_type in REQUIRED_MODEL_ENTRY_KEYS.items():
                if entry_key not in model_entry:
                    errors.append(f"Missing required key: models.{key}.{entry_key}")
                    continue
                elif not isinstance(model_entry[entry_key], expected_type):
                    errors.append(
                        f"models.{key}.{entry_key} must be {_article(expected_type)} "
                        f"{_type_name(expected_type)}, got {type(model_entry[entry_key]).__name__}"
                    )

            provider = model_entry.get("provider")
            if isinstance(provider, str) and provider not in VALID_PROVIDERS:
                errors.append(
                    f"models.{key}.provider must be one of {sorted(VALID_PROVIDERS)}, "
                    f"got {provider!r}"
                )

    # pipeline.*
    pipeline_cfg = config.get("pipeline")
    if isinstance(pipeline_cfg, dict):
        from pipeline.opencode.settings import OpenCodeSettings, selected_executor
        try:
            executor = selected_executor(config)
            native = OpenCodeSettings.load(pipeline_cfg.get("opencode"))
            if native.model_provider == "chatgpt" and executor != "opencode_agent":
                errors.append("ChatGPT subscription requires pipeline.executor=opencode_agent")
            if executor == "opencode_agent" and native.model_provider == "chatgpt":
                for role in REQUIRED_MODEL_KEYS:
                    model_entries = config.get("models")
                    model = model_entries.get(role, {}) if isinstance(model_entries, dict) else {}
                    model = model.get("model") if isinstance(model, dict) else None
                    if not isinstance(model, str) or not model.startswith("gpt-") or "/" in model:
                        errors.append(f"models.{role}.model must be an explicit GPT model ID for ChatGPT")
            if executor == "opencode_agent" and native.model_provider == "litellm":
                for name in ("litellm_url", "litellm_key"):
                    if not isinstance(config.get(name), str) or not config[name].strip():
                        errors.append(f"{name} must be non-empty for opencode_agent")
        except ValueError as error:
            errors.append(str(error))
        for key, expected_type in REQUIRED_PIPELINE_KEYS.items():
            if key not in pipeline_cfg:
                errors.append(f"Missing required key: pipeline.{key}")
            elif not isinstance(pipeline_cfg[key], expected_type) or (
                expected_type is int and isinstance(pipeline_cfg[key], bool)
            ):
                errors.append(
                    f"pipeline.{key} must be {_article(expected_type)} {_type_name(expected_type)}, "
                    f"got {type(pipeline_cfg[key]).__name__}"
                )

        for key, expected_type in OPTIONAL_PIPELINE_KEYS.items():
            if key not in pipeline_cfg:
                continue
            if not isinstance(pipeline_cfg[key], expected_type) or (
                expected_type is int and isinstance(pipeline_cfg[key], bool)
            ):
                errors.append(
                    f"pipeline.{key} must be {_article(expected_type)} {_type_name(expected_type)}, "
                    f"got {type(pipeline_cfg[key]).__name__}"
                )

    if isinstance(pipeline_cfg, dict) and isinstance(pipeline_cfg.get("typescript_node"), str):
        if not Path(pipeline_cfg["typescript_node"]).is_absolute():
            errors.append("pipeline.typescript_node must be an absolute Node executable path")

    # languages.*
    languages = config.get("languages")
    if isinstance(languages, dict):
        if not languages:
            errors.append("languages must be a non-empty dict (at least one language entry)")
        for lang_name, lang_cfg in languages.items():
            if not isinstance(lang_cfg, dict):
                errors.append(
                    f"languages.{lang_name} must be an object, got {type(lang_cfg).__name__}"
                )
                continue

            for key, expected_types in REQUIRED_LANGUAGE_KEYS.items():
                if key not in lang_cfg:
                    errors.append(f"Missing required key: languages.{lang_name}.{key}")
                    continue

                value = lang_cfg[key]
                if not isinstance(value, expected_types):
                    type_names = " or ".join(_type_name(t) for t in expected_types)
                    errors.append(
                        f"languages.{lang_name}.{key} must be {type_names}, "
                        f"got {type(value).__name__}"
                    )

            for key, expected_types in OPTIONAL_LANGUAGE_KEYS.items():
                if key not in lang_cfg:
                    continue
                value = lang_cfg[key]
                if not isinstance(value, expected_types):
                    type_names = " or ".join(_type_name(t) for t in expected_types)
                    errors.append(
                        f"languages.{lang_name}.{key} must be {type_names}, "
                        f"got {type(value).__name__}"
                    )

    return errors
