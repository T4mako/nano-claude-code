import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values


BASE_URL_KEYS = ("BASE_URL", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL")
API_KEY_KEYS = ("API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")
MODEL_KEYS = (
    "MODEL_ID",
    "ANTHROPIC_MODEL",
    "MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME",
    "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME",
    "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
)


@dataclass(frozen=True)
class ModelConfig:
    base_url: str | None
    api_key: str
    model: str
    model_candidates: tuple[str, ...]


def load_model_environment(workdir: Path) -> None:
    """Load project .env first, then fill missing values from ~/.claude/settings.json."""
    project_env = _read_project_env(workdir)
    settings_env = _read_claude_settings_env()

    _load_group(BASE_URL_KEYS, project_env, settings_env)
    _load_group(API_KEY_KEYS, project_env, settings_env)
    _load_group(MODEL_KEYS, project_env, settings_env)


def get_model_config(workdir: Path) -> ModelConfig:
    load_model_environment(workdir)
    model_candidates = get_model_candidates(workdir)
    return ModelConfig(
        base_url=_first_env(BASE_URL_KEYS),
        api_key=_require_env(API_KEY_KEYS, workdir),
        model=model_candidates[0] if model_candidates else _require_env(MODEL_KEYS, workdir),
        model_candidates=model_candidates,
    )


def get_model_candidates(workdir: Path) -> tuple[str, ...]:
    project_env = _read_project_env(workdir)
    settings_env = _read_claude_settings_env()
    values: list[str] = []
    seen: set[str] = set()

    for source in (project_env, settings_env, os.environ):
        for key in MODEL_KEYS:
            value = source.get(key) if isinstance(source, dict) else os.getenv(key)
            if value and str(value) not in seen:
                values.append(str(value))
                seen.add(str(value))

    return tuple(values)


def _read_claude_settings_env() -> dict:
    settings_path = Path.home() / ".claude" / "settings.json"
    if not settings_path.exists():
        return {}

    try:
        data = json.loads(settings_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}

    env = data.get("env", {})
    return env if isinstance(env, dict) else {}


def _read_project_env(workdir: Path) -> dict:
    env_path = workdir / ".env"
    if not env_path.exists():
        return {}
    return {
        key: value
        for key, value in dotenv_values(env_path).items()
        if value not in (None, "")
    }


def _load_group(keys: tuple[str, ...], project_env: dict, settings_env: dict) -> None:
    value = (
        _first_mapping_value(project_env, keys)
        or _first_mapping_value(settings_env, keys)
        or _first_env(keys)
    )
    if not value:
        return

    for key in keys:
        os.environ[key] = str(value)


def _first_env(keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = os.getenv(key)
        if value:
            return value
    return None


def _first_mapping_value(mapping: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if value:
            return str(value)
    return None


def _require_env(keys: tuple[str, ...], workdir: Path) -> str:
    value = _first_env(keys)
    if value:
        return value

    names = ", ".join(keys)
    raise RuntimeError(
        f"Missing required model configuration: {names}. "
        f"Create {workdir / '.env'} or set env in {Path.home() / '.claude' / 'settings.json'}."
    )
