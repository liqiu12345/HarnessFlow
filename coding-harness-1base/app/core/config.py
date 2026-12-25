from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.limits import HARD_MAX_TASKS

_PROJECT_ENV = Path(__file__).resolve().parents[2] / ".env"
_SHARED_SECRETS = Path.home() / ".codingflow" / "secrets.env"


def _env_files() -> tuple[str, ...]:
    # Later files win in pydantic-settings; shared secrets fill empty project keys.
    files = [str(_PROJECT_ENV)]
    if _SHARED_SECRETS.is_file():
        files.append(str(_SHARED_SECRETS))
    return tuple(files)


class Settings(BaseSettings):
    app_env: str = "local"
    database_url: str = "sqlite:///./.coding-agent/coding-agent.db"
    # Preferred: Codex CLI shell + DeepSeek model backend (see codex_backend.py).
    # Legacy escape hatch: DEFAULT_EXECUTOR=deepseek (in-process tool loop).
    default_executor: str = "codex"
    default_planner: str = "openai"
    default_reviewer: str = "command"
    default_strategy: str = "skeleton-first"
    default_max_tasks: int = 6
    hard_max_tasks: int = HARD_MAX_TASKS
    max_task_attempts: int = 2
    retry_feedback_max_chars: int = 10000
    llm_provider: str = "openai"
    openai_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str = "deepseek-v4-flash"
    openai_timeout_seconds: float = 60.0
    planner_temperature: float = 0.1
    codex_command: str = "codex"
    # When true, CodexExecutor writes an isolated CODEX_HOME pointing at DeepSeek.
    codex_use_deepseek_backend: bool = True
    # Empty → ~/.coding-agent/codex-home-deepseek
    codex_home: str = ""
    # Codex catalog slug; aliases like deepseek-chat → deepseek-flash are resolved.
    codex_model: str = "deepseek-flash"
    claude_command: str = "claude"
    claude_permission_mode: str = "acceptEdits"
    executor_timeout_seconds: float = 3600.0
    executor_max_tool_rounds: int = 80
    executor_temperature: float = 0.2
    verification_timeout_seconds: float = 300.0
    require_clean_git_worktree: bool = False
    commit_on_success: bool = False
    default_output_format: str = "human"
    log_level: str = "INFO"

    model_config = SettingsConfigDict(env_file=_env_files(), env_file_encoding="utf-8", extra="ignore")


settings = Settings()
