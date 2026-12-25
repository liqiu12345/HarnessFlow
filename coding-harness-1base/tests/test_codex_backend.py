from __future__ import annotations

from pathlib import Path

import pytest

from app.core.exceptions import ValidationError
from app.executors.codex_backend import (
    ensure_codex_deepseek_backend,
    resolve_codex_model,
    render_config_toml,
)
from app.executors.factory import ExecutorFactory


def test_resolve_codex_model_aliases():
    assert resolve_codex_model("deepseek-chat") == "deepseek-flash"
    assert resolve_codex_model("deepseek-v4-flash") == "deepseek-flash"
    assert resolve_codex_model("deepseek-reasoner") == "deepseek-v4-pro"
    assert resolve_codex_model("deepseek-flash") == "deepseek-flash"


def test_ensure_codex_deepseek_backend_writes_isolated_home(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "app.executors.codex_backend.settings.openai_api_key",
        "sk-test-key",
        raising=False,
    )
    home = tmp_path / "codex-home"
    meta = ensure_codex_deepseek_backend(
        codex_home=home,
        api_key="sk-test-key",
        base_url="https://api.deepseek.com",
        model="deepseek-chat",
    )
    assert Path(meta["config_path"]).is_file()
    assert Path(meta["models_path"]).is_file()
    assert meta["model"] == "deepseek-flash"
    text = Path(meta["config_path"]).read_text(encoding="utf-8")
    assert 'model_provider = "deepseek"' in text
    assert 'wire_api = "responses"' in text
    assert "sk-test-key" in text
    assert 'web_search = "disabled"' in text


def test_ensure_requires_api_key(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "app.executors.codex_backend.settings.openai_api_key",
        None,
        raising=False,
    )
    with pytest.raises(ValidationError, match="OPENAI_API_KEY"):
        ensure_codex_deepseek_backend(codex_home=tmp_path / "x", api_key="")


def test_render_config_escapes_quotes():
    text = render_config_toml(
        api_key='sk-"quoted"',
        base_url="https://api.deepseek.com/",
        model="deepseek-flash",
        models_json_path=Path("/tmp/models.json"),
    )
    assert r'sk-\"quoted\"' in text


def test_factory_default_is_codex(monkeypatch):
    monkeypatch.setattr(
        "app.executors.factory.settings.default_executor",
        "codex",
        raising=False,
    )
    monkeypatch.setattr(
        "app.executors.codex.settings.codex_use_deepseek_backend",
        False,
        raising=False,
    )
    executor = ExecutorFactory.create()
    assert executor.display_name == "Codex"


def test_codex_executor_sets_codex_home(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "app.executors.codex.settings.codex_use_deepseek_backend",
        True,
        raising=False,
    )
    monkeypatch.setattr(
        "app.executors.codex_backend.settings.codex_use_deepseek_backend",
        True,
        raising=False,
    )
    monkeypatch.setattr(
        "app.executors.codex_backend.settings.openai_api_key",
        "sk-env-key",
        raising=False,
    )
    monkeypatch.setattr(
        "app.executors.codex_backend.settings.codex_home",
        str(tmp_path / "home"),
        raising=False,
    )
    monkeypatch.setattr(
        "app.executors.codex.settings.codex_command",
        "codex",
        raising=False,
    )
    from app.executors.codex import CodexExecutor

    env = CodexExecutor().subprocess_env()
    assert env is not None
    assert env["CODEX_HOME"] == str((tmp_path / "home").resolve()) or env[
        "CODEX_HOME"
    ].endswith("home")
    assert Path(env["CODEX_HOME"], "config.toml").is_file()
    assert env["CODING_AGENT_CODEX_BACKEND"] == "deepseek"
