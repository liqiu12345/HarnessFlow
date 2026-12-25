"""Codex CLI + DeepSeek Responses API backend (isolated CODEX_HOME).

Preferred coding path: shell/sandbox from Codex CLI, model from DeepSeek.
Writes config under a harness-owned CODEX_HOME so we do not clobber the
user's global ~/.codex ChatGPT login profile.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.exceptions import ValidationError

# Codex catalog slugs from DeepSeek's official Codex integration docs.
_CODEX_MODEL_ALIASES = {
    "deepseek-chat": "deepseek-flash",
    "deepseek-v4-flash": "deepseek-flash",
    "deepseek-flash": "deepseek-flash",
    "deepseek-reasoner": "deepseek-v4-pro",
    "deepseek-v4-pro": "deepseek-v4-pro",
    "deepseek-pro": "deepseek-v4-pro",
}


def resolve_codex_model(model: str | None) -> str:
    raw = (model or settings.codex_model or settings.openai_model or "deepseek-flash").strip()
    key = raw.lower()
    if key in _CODEX_MODEL_ALIASES:
        return _CODEX_MODEL_ALIASES[key]
    if key.startswith("deepseek") and "pro" in key:
        return "deepseek-v4-pro"
    if key.startswith("deepseek"):
        return "deepseek-flash"
    return raw


def default_codex_home() -> Path:
    override = (settings.codex_home or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".coding-agent" / "codex-home-deepseek"


def _normalize_base_url(url: str | None) -> str:
    base = (url or settings.openai_base_url or "https://api.deepseek.com").strip().rstrip("/")
    if not base.endswith("/"):
        base = base + "/"
    return base


def _minimal_models_catalog() -> dict[str, Any]:
    """Compact catalog sufficient for Codex to list DeepSeek models.

    Full agent instruction templates live in DeepSeek's official setup script;
    Codex falls back to built-in prompts when model_messages is omitted.
    """
    levels = [
        {"effort": "low", "description": "Fast responses with lighter reasoning"},
        {"effort": "high", "description": "Extra high reasoning depth for complex problems"},
        {"effort": "max", "description": "Maximum reasoning depth for the hardest problems"},
    ]
    return {
        "models": [
            {
                "slug": "deepseek-flash",
                "display_name": "DeepSeek-Flash",
                "description": "DeepSeek frontier coding model (Codex backend).",
                "context_window": 1048576,
                "max_context_window": 1048576,
                "effective_context_window_percent": 95,
                "supported_in_api": True,
                "visibility": "list",
                "input_modalities": ["text", "image"],
                "default_reasoning_level": "high",
                "supported_reasoning_levels": levels,
                "shell_type": "shell_command",
                "priority": 1,
            },
            {
                "slug": "deepseek-v4-pro",
                "display_name": "DeepSeek-V4-Pro",
                "description": "DeepSeek most capable coding model (Codex backend).",
                "context_window": 1048576,
                "max_context_window": 1048576,
                "effective_context_window_percent": 95,
                "supported_in_api": True,
                "visibility": "list",
                "input_modalities": ["text"],
                "default_reasoning_level": "high",
                "supported_reasoning_levels": levels,
                "shell_type": "shell_command",
                "priority": 2,
            },
        ]
    }


def render_config_toml(
    *,
    api_key: str,
    base_url: str,
    model: str,
    models_json_path: Path,
) -> str:
    # TOML string escaping for paths / keys
    def q(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    catalog = str(models_json_path).replace("\\", "/")
    return "\n".join(
        [
            f"model = {q(model)}",
            'model_provider = "deepseek"',
            'preferred_auth_method = "apikey"',
            'forced_login_method = "api"',
            'model_reasoning_effort = "high"',
            "show_raw_agent_reasoning = true",
            "suppress_unstable_features_warning = true",
            # Prefer text coding; avoid Alpha Search billing surprises in CI/agent runs.
            'web_search = "disabled"',
            f"model_catalog_json = {q(catalog)}",
            "",
            "[features]",
            "standalone_web_search = false",
            "",
            "[model_providers.deepseek]",
            'name = "deepseek"',
            f"base_url = {q(base_url)}",
            'wire_api = "responses"',
            f"experimental_bearer_token = {q(api_key)}",
            "supports_standalone_web_search = false",
            "",
        ]
    )


def ensure_codex_deepseek_backend(
    *,
    codex_home: Path | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Materialize isolated Codex config pointing at DeepSeek. Returns meta for logs."""
    key = (api_key if api_key is not None else settings.openai_api_key) or ""
    key = key.strip()
    if not key:
        raise ValidationError(
            "OPENAI_API_KEY is required for Codex+DeepSeek backend "
            "(DeepSeek Platform key; used as Codex experimental_bearer_token)"
        )

    home = Path(codex_home) if codex_home else default_codex_home()
    home.mkdir(parents=True, exist_ok=True)
    models_path = home / "models.json"
    config_path = home / "config.toml"

    resolved_model = resolve_codex_model(model)
    resolved_base = _normalize_base_url(base_url)
    models_path.write_text(
        json.dumps(_minimal_models_catalog(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    config_path.write_text(
        render_config_toml(
            api_key=key,
            base_url=resolved_base,
            model=resolved_model,
            models_json_path=models_path,
        ),
        encoding="utf-8",
    )
    return {
        "codex_home": str(home),
        "config_path": str(config_path),
        "models_path": str(models_path),
        "model": resolved_model,
        "base_url": resolved_base,
        "provider": "deepseek",
    }


def codex_subprocess_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Env for Codex CLI subprocess: isolated CODEX_HOME + DeepSeek backend files."""
    env = dict(base_env if base_env is not None else os.environ)
    if not settings.codex_use_deepseek_backend:
        return env
    meta = ensure_codex_deepseek_backend()
    env["CODEX_HOME"] = meta["codex_home"]
    # Hint for logs / downstream; Codex itself reads CODEX_HOME/config.toml.
    env["CODING_AGENT_CODEX_BACKEND"] = "deepseek"
    env["CODING_AGENT_CODEX_MODEL"] = meta["model"]
    return env


def redact_codex_home_hint(text: str) -> str:
    """Strip bearer tokens if a config path leaked into logs (belt-and-suspenders)."""
    return re.sub(
        r'(experimental_bearer_token\s*=\s*")[^"]+(")',
        r"\1***\2",
        text or "",
    )
