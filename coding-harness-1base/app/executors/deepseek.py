from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path

from app.core.config import settings
from app.core.exceptions import ValidationError
from app.executors.base import CodingExecutor
from app.executors.codex import CodexExecutor
from app.executors.flow_policy import check_tool_call, filter_tools, load_policy
from app.schemas.task import CodingTask, ExecutionContext, ExecutionResult
from app.utils.redaction import redact_text

# Stop empty rewrite loops (same path + same bytes) before hitting max_tool_rounds.
_MAX_IDENTICAL_WRITES = 3

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and directories under a path relative to the project root.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path. Use '.' for project root.",
                    }
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file relative to the project root.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a UTF-8 text file relative to the project root. Parent dirs are created automatically.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "content": {"type": "string", "description": "Full file content."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Call when the coding task is done. Provide a short summary of what changed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "Short summary of completed work.",
                    }
                },
                "required": ["summary"],
            },
        },
    },
]

SYSTEM_PROMPT = """你是本地项目编码执行器。你必须通过工具修改项目文件来完成任务。

硬性规则：
1. 只能使用提供的工具；路径必须是相对项目根目录的相对路径。
2. 探测要短：最多 2～3 次 list_dir/read_file 看清任务范围内的现有文件，然后立刻 write_file 实现。
3. 禁止空转：不要反复读同一文件，不要进入 .coding-agent/、.flow/、__pycache__/、历史 runs 或 verification.log。
4. 优先落地可运行代码。若需求含健康/信息/回显接口，优先实现 GET /health、GET /ready、GET /v1/info（或文档中的 /api/v1/info）与 POST /v1/echo（或 /api/v1/echo），再补测试与 README。
5. 只改任务范围内必要的文件，不要无关重构，不要提交 git。
6. 完成后必须调用 finish，并给出简短摘要。
7. 不要输出与工具调用无关的长篇解释。
8. 若 write_file 返回 unchanged=true（内容未变），禁止继续重写同一文件；应改测/改逻辑，或立即 finish。
"""


class DeepSeekExecutor(CodingExecutor):
    """Coding executor backed by DeepSeek (OpenAI-compatible) tool calling."""

    display_name = "DeepSeek"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        max_rounds: int | None = None,
        temperature: float | None = None,
    ):
        self.api_key = api_key if api_key is not None else settings.openai_api_key
        self.base_url = base_url if base_url is not None else settings.openai_base_url
        self.model = model or settings.openai_model
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.executor_timeout_seconds
        )
        self.max_rounds = max_rounds if max_rounds is not None else settings.executor_max_tool_rounds
        self.temperature = (
            settings.executor_temperature if temperature is None else temperature
        )
        if not self.api_key:
            raise ValidationError("OPENAI_API_KEY is required when DEFAULT_EXECUTOR=deepseek")
        if self.timeout_seconds <= 0:
            raise ValidationError("executor timeout must be greater than zero")
        if self.max_rounds <= 0:
            raise ValidationError("executor max tool rounds must be greater than zero")
        # Reuse shared prompt formatting from CLI executors.
        self._prompt_helper = CodexExecutor(command="codex", timeout_seconds=self.timeout_seconds)

    def execute(
        self,
        task: CodingTask,
        context: ExecutionContext,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecutionResult:
        Path(context.task_dir).mkdir(parents=True, exist_ok=True)
        log_path = Path(context.task_dir) / "executor.log"
        workspace = Path(context.path).resolve()
        workspace.mkdir(parents=True, exist_ok=True)

        prompt = self._prompt_helper.build_prompt(
            task,
            context.retry_feedback,
            completed_tasks=context.completed_tasks,
            project_memory=context.project_memory,
        )
        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]

        started = time.monotonic()
        written_files: list[str] = []
        finished_summary: str | None = None
        output_chunks: list[str] = []
        rounds_completed = 0
        identical_write_streak = 0
        last_write_sig: tuple[str, str] | None = None
        flow_policy = load_policy(workspace)
        active_tools = filter_tools(TOOLS, flow_policy)
        if flow_policy.get("max_tool_rounds"):
            try:
                self.max_rounds = min(self.max_rounds, int(flow_policy["max_tool_rounds"]))
            except (TypeError, ValueError):
                pass

        def emit(line: str) -> None:
            output_chunks.append(line if line.endswith("\n") else line + "\n")
            if on_output:
                on_output(line.rstrip("\n"))

        def write_budget_usage(*, status: str, detail: str = "") -> None:
            self._write_budget_usage(
                workspace,
                tool_rounds=rounds_completed,
                max_rounds=self.max_rounds,
                status=status,
                detail=detail,
                written_files=len(written_files),
            )

        def note_write_result(path: str, result: dict) -> None:
            nonlocal identical_write_streak, last_write_sig, finished_summary
            if not result.get("ok"):
                identical_write_streak = 0
                last_write_sig = None
                return
            digest = str(result.get("sha256") or "")
            sig = (path, digest)
            if result.get("unchanged") or (last_write_sig is not None and sig == last_write_sig):
                identical_write_streak += 1
            else:
                identical_write_streak = 0
            last_write_sig = sig
            if identical_write_streak >= _MAX_IDENTICAL_WRITES:
                finished_summary = (
                    f"stopped after {identical_write_streak} identical write_file "
                    f"calls on {path}; call finish instead of rewriting unchanged content"
                )

        try:
            from openai import OpenAI
        except ImportError as exc:
            message = "openai package is not installed; run pip install -e '.[test]'"
            log_path.write_text(message, encoding="utf-8")
            write_budget_usage(status="error", detail="openai_missing")
            return ExecutionResult(
                success=False,
                summary=message,
                error_message=str(exc),
                log_path=str(log_path),
            )

        client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=min(120.0, self.timeout_seconds),
        )

        try:
            with log_path.open("w", encoding="utf-8") as log_file:
                log_file.write(
                    f"$ deepseek-executor model={self.model} base_url={self.base_url}\n\n"
                )
                log_file.write(f"TASK PROMPT:\n{redact_text(prompt)}\n\n")

                for round_index in range(1, self.max_rounds + 1):
                    rounds_completed = round_index
                    elapsed = time.monotonic() - started
                    if elapsed >= self.timeout_seconds:
                        message = (
                            f"{self.display_name} execution timed out after "
                            f"{self.timeout_seconds:g}s"
                        )
                        emit(message)
                        log_file.write(message + "\n")
                        write_budget_usage(status="timeout", detail=message)
                        return ExecutionResult(
                            success=False,
                            summary=message,
                            exit_code=1,
                            stdout="".join(output_chunks),
                            error_message=message,
                            log_path=str(log_path),
                        )

                    emit(f"[round {round_index}] calling {self.model}")
                    log_file.write(f"[round {round_index}] chat.completions.create\n")
                    log_file.flush()
                    response = client.chat.completions.create(
                        model=self.model,
                        temperature=self.temperature,
                        messages=messages,
                        tools=active_tools,
                        tool_choice="auto",
                    )
                    message = response.choices[0].message
                    tool_calls = message.tool_calls or []

                    assistant_message: dict = {"role": "assistant", "content": message.content or ""}
                    if tool_calls:
                        assistant_message["tool_calls"] = [
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {
                                    "name": call.function.name,
                                    "arguments": call.function.arguments or "{}",
                                },
                            }
                            for call in tool_calls
                        ]
                    messages.append(assistant_message)

                    if message.content:
                        emit(message.content)
                        log_file.write(message.content + "\n")

                    if not tool_calls:
                        # Model stopped without finish; treat as soft completion if files changed.
                        if written_files:
                            finished_summary = (
                                message.content
                                or f"updated {len(written_files)} file(s): {', '.join(written_files)}"
                            )
                            break
                        fail = f"{self.display_name} stopped without tool calls or file changes"
                        emit(fail)
                        log_file.write(fail + "\n")
                        write_budget_usage(status="failed", detail=fail)
                        return ExecutionResult(
                            success=False,
                            summary=fail,
                            exit_code=1,
                            stdout="".join(output_chunks),
                            error_message=fail,
                            log_path=str(log_path),
                        )

                    stop_after_tools = False
                    for call in tool_calls:
                        name = call.function.name
                        try:
                            args = json.loads(call.function.arguments or "{}")
                        except json.JSONDecodeError:
                            args = {}
                            result = {"ok": False, "error": "invalid JSON arguments"}
                        else:
                            denied = check_tool_call(
                                name=name,
                                args=args,
                                workspace=workspace,
                                policy=flow_policy,
                            )
                            if denied is not None:
                                result = denied
                            else:
                                result = self._dispatch_tool(
                                    name=name,
                                    args=args,
                                    workspace=workspace,
                                    written_files=written_files,
                                )
                            if name == "write_file":
                                note_write_result(str(args.get("path", "")), result)
                            if name == "finish" and result.get("ok"):
                                finished_summary = str(result.get("summary") or "done")
                                stop_after_tools = True

                        tool_payload = json.dumps(result, ensure_ascii=False)
                        emit(f"[tool {name}] {tool_payload[:500]}")
                        log_file.write(f"[tool {name}] {tool_payload}\n")
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_payload,
                            }
                        )

                    log_file.flush()
                    if stop_after_tools:
                        break
                    if identical_write_streak >= _MAX_IDENTICAL_WRITES:
                        stop_msg = finished_summary or "identical write_file loop detected"
                        emit(stop_msg)
                        log_file.write(stop_msg + "\n")
                        break
                else:
                    message = (
                        f"{self.display_name} exceeded max tool rounds "
                        f"({self.max_rounds})"
                    )
                    emit(message)
                    log_file.write(message + "\n")
                    write_budget_usage(status="max_rounds", detail=message)
                    return ExecutionResult(
                        success=False,
                        summary=message,
                        exit_code=1,
                        stdout="".join(output_chunks),
                        error_message=message,
                        log_path=str(log_path),
                    )

                summary = finished_summary or (
                    f"updated {len(written_files)} file(s)"
                    if written_files
                    else f"{self.display_name} finished with no file changes"
                )
                success = bool(written_files) or bool(finished_summary)
                # Prefer requiring either finish or writes; empty finish alone can be success for no-op fixes.
                if not written_files and not finished_summary:
                    success = False
                final_line = f"{self.display_name} done: {summary}"
                emit(final_line)
                log_file.write(final_line + "\n")
                write_budget_usage(
                    status="success" if success else "failed",
                    detail=summary,
                )
                return ExecutionResult(
                    success=success,
                    summary=summary if success else f"{self.display_name} execution failed: {summary}",
                    exit_code=0 if success else 1,
                    stdout="".join(output_chunks),
                    error_message=None if success else summary,
                    log_path=str(log_path),
                )
        except Exception as exc:  # noqa: BLE001 - surface provider/runtime failures to harness
            message = f"{self.display_name} execution error: {exc}"
            emit(message)
            with log_path.open("a", encoding="utf-8") as log_file:
                log_file.write(message + "\n")
            write_budget_usage(status="error", detail=str(exc))
            return ExecutionResult(
                success=False,
                summary=message,
                exit_code=1,
                stdout="".join(output_chunks),
                error_message=str(exc),
                log_path=str(log_path),
            )

    @staticmethod
    def _write_budget_usage(
        workspace: Path,
        *,
        tool_rounds: int,
        max_rounds: int,
        status: str,
        detail: str = "",
        written_files: int = 0,
    ) -> None:
        """Persist real tool-round usage for flow BudgetGuard to ingest."""
        try:
            flow_dir = workspace / ".flow"
            flow_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "executor": "deepseek",
                "tool_rounds": int(tool_rounds),
                "max_rounds": int(max_rounds),
                "status": status,
                "detail": (detail or "")[:500],
                "written_files": int(written_files),
                "ts": time.time(),
            }
            (flow_dir / "budget_usage.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    def _dispatch_tool(
        self,
        *,
        name: str,
        args: dict,
        workspace: Path,
        written_files: list[str],
    ) -> dict:
        if name == "list_dir":
            return self._list_dir(workspace, str(args.get("path", ".")))
        if name == "read_file":
            return self._read_file(workspace, str(args.get("path", "")))
        if name == "write_file":
            path = str(args.get("path", ""))
            content = args.get("content", "")
            if not isinstance(content, str):
                content = str(content)
            result = self._write_file(workspace, path, content)
            if result.get("ok"):
                rel = str(result.get("path") or path)
                if rel not in written_files:
                    written_files.append(rel)
            return result
        if name == "finish":
            summary = str(args.get("summary") or "").strip()
            if not summary:
                return {"ok": False, "error": "summary is required"}
            return {"ok": True, "summary": summary}
        return {"ok": False, "error": f"unknown tool: {name}"}

    def _resolve_in_workspace(self, workspace: Path, relative: str) -> Path:
        raw = (relative or ".").strip() or "."
        candidate = (workspace / raw).resolve()
        try:
            candidate.relative_to(workspace)
        except ValueError as exc:
            raise ValidationError(f"path escapes workspace: {relative}") from exc
        return candidate

    def _list_dir(self, workspace: Path, relative: str) -> dict:
        try:
            target = self._resolve_in_workspace(workspace, relative)
        except ValidationError as exc:
            return {"ok": False, "error": str(exc)}
        if not target.exists():
            return {"ok": False, "error": f"path not found: {relative}"}
        if not target.is_dir():
            return {"ok": False, "error": f"not a directory: {relative}"}
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            kind = "dir" if child.is_dir() else "file"
            entries.append({"name": child.name, "type": kind})
        return {"ok": True, "path": relative or ".", "entries": entries}

    def _read_file(self, workspace: Path, relative: str) -> dict:
        if not relative:
            return {"ok": False, "error": "path is required"}
        try:
            target = self._resolve_in_workspace(workspace, relative)
        except ValidationError as exc:
            return {"ok": False, "error": str(exc)}
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"file not found: {relative}"}
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return {"ok": False, "error": "file is not valid UTF-8 text"}
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        # Cap extremely large files in tool responses.
        max_chars = 80_000
        truncated = len(content) > max_chars
        return {
            "ok": True,
            "path": relative,
            "content": content[:max_chars],
            "truncated": truncated,
        }

    def _write_file(self, workspace: Path, relative: str, content: str) -> dict:
        if not relative:
            return {"ok": False, "error": "path is required"}
        try:
            target = self._resolve_in_workspace(workspace, relative)
        except ValidationError as exc:
            return {"ok": False, "error": str(exc)}
        encoded = content.encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        unchanged = False
        if target.exists() and target.is_file():
            try:
                unchanged = target.read_bytes() == encoded
            except OSError:
                unchanged = False
        if unchanged:
            return {
                "ok": True,
                "path": relative,
                "bytes": len(encoded),
                "sha256": digest,
                "unchanged": True,
                "hint": (
                    "file content unchanged; do not rewrite the same bytes — "
                    "adjust the fix or call finish"
                ),
            }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "path": relative,
            "bytes": len(encoded),
            "sha256": digest,
            "unchanged": False,
        }
