from pathlib import Path

import pytest

from app.core.exceptions import ValidationError
from app.executors.deepseek import DeepSeekExecutor
from app.executors.factory import ExecutorFactory
from app.schemas.task import CodingTask, ExecutionContext


def _task() -> CodingTask:
    return CodingTask(
        task_id="1f5d4b25-1d0e-4910-9d26-14c0d56e3c21",
        order_index=1,
        title="写一个 hello 文件",
        description="在项目根目录创建 hello.txt，内容为 hello deepseek",
        scope=["."],
        acceptance_criteria=["hello.txt 存在"],
    )


def test_executor_factory_creates_deepseek_executor(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    executor = ExecutorFactory.create("deepseek")
    assert isinstance(executor, DeepSeekExecutor)


def test_deepseek_executor_requires_api_key(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", None)
    with pytest.raises(ValidationError, match="OPENAI_API_KEY"):
        DeepSeekExecutor()


def test_deepseek_executor_path_escape_rejected(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    executor = DeepSeekExecutor()
    result = executor._write_file(tmp_path.resolve(), "../outside.txt", "x")
    assert result["ok"] is False
    assert "escapes workspace" in result["error"]


def test_deepseek_executor_write_and_read_roundtrip(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    executor = DeepSeekExecutor()
    workspace = tmp_path.resolve()
    written = executor._write_file(workspace, "hello.txt", "hello deepseek")
    assert written["ok"] is True
    read = executor._read_file(workspace, "hello.txt")
    assert read["ok"] is True
    assert read["content"] == "hello deepseek"


def test_deepseek_executor_runs_mocked_tool_loop(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "executor_max_tool_rounds", 5)

    class _Fn:
        def __init__(self, name: str, arguments: str):
            self.name = name
            self.arguments = arguments

    class _Call:
        def __init__(self, id: str, name: str, arguments: str):
            self.id = id
            self.function = _Fn(name, arguments)

    class _Message:
        def __init__(self, content, tool_calls):
            self.content = content
            self.tool_calls = tool_calls

    class _Choice:
        def __init__(self, message):
            self.message = message

    class _Response:
        def __init__(self, message):
            self.choices = [_Choice(message)]

    class _Completions:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return _Response(
                    _Message(
                        "",
                        [
                            _Call(
                                "1",
                                "write_file",
                                '{"path":"hello.txt","content":"hello deepseek"}',
                            )
                        ],
                    )
                )
            return _Response(
                _Message(
                    "",
                    [_Call("2", "finish", '{"summary":"created hello.txt"}')],
                )
            )

    class _Chat:
        def __init__(self):
            self.completions = _Completions()

    class _Client:
        def __init__(self, **kwargs):
            self.chat = _Chat()

    monkeypatch.setattr("openai.OpenAI", _Client)

    executor = DeepSeekExecutor()
    workdir = tmp_path / "project"
    workdir.mkdir()
    task_dir = tmp_path / "attempt"
    result = executor.execute(
        _task(),
        ExecutionContext(run_id="run", path=str(workdir), task_dir=str(task_dir)),
    )

    assert result.success is True
    assert "hello.txt" in result.summary or "created hello.txt" in result.summary
    assert (workdir / "hello.txt").read_text(encoding="utf-8") == "hello deepseek"


def test_deepseek_executor_write_file_detects_unchanged(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    executor = DeepSeekExecutor()
    workspace = tmp_path.resolve()
    first = executor._write_file(workspace, "same.txt", "payload")
    second = executor._write_file(workspace, "same.txt", "payload")
    assert first["ok"] is True
    assert first.get("unchanged") is False
    assert second["ok"] is True
    assert second.get("unchanged") is True
    assert second.get("sha256") == first.get("sha256")
    assert "unchanged" in str(second.get("hint", "")).lower() or second.get("unchanged")


def test_deepseek_executor_stops_identical_write_loop(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.executors import deepseek as deepseek_mod

    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "executor_max_tool_rounds", 20)
    monkeypatch.setattr(deepseek_mod, "_MAX_IDENTICAL_WRITES", 3)

    class _Fn:
        def __init__(self, name: str, arguments: str):
            self.name = name
            self.arguments = arguments

    class _Call:
        def __init__(self, id: str, name: str, arguments: str):
            self.id = id
            self.function = _Fn(name, arguments)

    class _Message:
        def __init__(self, content, tool_calls):
            self.content = content
            self.tool_calls = tool_calls

    class _Choice:
        def __init__(self, message):
            self.message = message

    class _Response:
        def __init__(self, message):
            self.choices = [_Choice(message)]

    class _Completions:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            # Keep rewriting the same file forever unless the executor breaks the loop.
            return _Response(
                _Message(
                    "",
                    [
                        _Call(
                            str(self.calls),
                            "write_file",
                            '{"path":"loop.txt","content":"same-bytes"}',
                        )
                    ],
                )
            )

    class _Chat:
        def __init__(self):
            self.completions = _Completions()

    class _Client:
        def __init__(self, **kwargs):
            self.chat = _Chat()

    monkeypatch.setattr("openai.OpenAI", _Client)

    executor = DeepSeekExecutor()
    workdir = tmp_path / "project"
    workdir.mkdir()
    task_dir = tmp_path / "attempt"
    result = executor.execute(
        _task(),
        ExecutionContext(run_id="run", path=str(workdir), task_dir=str(task_dir)),
    )

    assert result.success is True
    assert "identical write_file" in (result.summary or "")
    log_text = Path(result.log_path).read_text(encoding="utf-8")
    write_rounds = log_text.count("[tool write_file]")
    assert 3 <= write_rounds <= 5
    assert "exceeded max tool rounds" not in log_text
