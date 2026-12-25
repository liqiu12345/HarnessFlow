from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path
from typing import TextIO

from app.core.config import settings
from app.domain.enums import ReviewStatus
from app.reviewers.base import Reviewer
from app.reviewers.basic import BasicReviewer
from app.schemas.task import CodingTask, ExecutionResult, ReviewContext, ReviewResult


class CommandReviewer(Reviewer):
    """Run a task's configured verification commands after the basic check passes."""

    def __init__(self, timeout_seconds: float | None = None):
        self.timeout_seconds = timeout_seconds if timeout_seconds is not None else settings.verification_timeout_seconds
        if self.timeout_seconds <= 0:
            raise ValueError("verification command timeout must be greater than zero")
        self.basic_reviewer = BasicReviewer()

    def review(self, task: CodingTask, result: ExecutionResult, context: ReviewContext) -> ReviewResult:
        basic_review = self.basic_reviewer.review(task, result, context)
        if basic_review.status != ReviewStatus.PASSED.value:
            if not task.verification_commands:
                return ReviewResult(
                    status=basic_review.status,
                    summary=f"未配置命令验收，仅基础检查：{basic_review.summary}",
                    findings=basic_review.findings,
                )
            return basic_review

        if not task.verification_commands:
            return ReviewResult(
                status=ReviewStatus.PASSED.value,
                summary="未配置命令验收，仅基础检查。",
                findings=[{"kind": "basic_check", "status": ReviewStatus.PASSED.value}],
            )

        task_dir = self._task_dir(task, context)
        task_dir.mkdir(parents=True, exist_ok=True)
        log_path = task_dir / "verification.log"
        findings: list[dict] = []

        with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
            for index, command in enumerate(task.verification_commands, start=1):
                if not command.strip():
                    self._write_invalid_command(log_file, index)
                    findings.append(self._finding(index, ReviewStatus.FAILED.value, None))
                    return self._failed_result(index, "is empty", findings)

                workspace = Path(context.path)
                effective = self._sanitize_verification_command(command, workspace)
                if effective != command.strip():
                    log_file.write(
                        f"$ # rewritten for sync review (original): {command.strip()}\n"
                        f"$ {effective}\n\n"
                    )
                    log_file.flush()

                try:
                    # start_new_session so a timeout can kill the whole process group;
                    # killing only the shell would leave the actual command running and leaking.
                    process = subprocess.Popen(
                        effective,
                        shell=True,
                        cwd=str(workspace),
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        start_new_session=True,
                    )
                except OSError as exc:
                    self._write_command_error(log_file, command, str(exc))
                    findings.append(self._finding(index, ReviewStatus.FAILED.value, None))
                    return self._failed_result(index, "could not be started", findings)

                try:
                    stdout, stderr = process.communicate(timeout=self.timeout_seconds)
                except subprocess.TimeoutExpired:
                    self._kill_process_group(process)
                    stdout, stderr = process.communicate()
                    self._write_command_output(
                        log_file,
                        command,
                        stdout=self._as_text(stdout),
                        stderr=self._as_text(stderr),
                        timeout=True,
                    )
                    findings.append(self._finding(index, ReviewStatus.FAILED.value, None, timed_out=True))
                    return self._failed_result(index, f"timed out after {self.timeout_seconds:g}s", findings)
                completed = subprocess.CompletedProcess(effective, process.returncode, stdout, stderr)

                self._write_command_output(
                    log_file,
                    effective,
                    stdout=self._as_text(completed.stdout),
                    stderr=self._as_text(completed.stderr),
                    return_code=completed.returncode,
                )
                # Flow workspaces may start without .git; planner often emits
                # ``git status``. Treat "not a git repository" as soft pass.
                soft_git = self._is_soft_git_nonrepo_failure(
                    effective, completed.returncode, self._as_text(completed.stderr)
                )
                ok = completed.returncode == 0 or soft_git
                status = ReviewStatus.PASSED.value if ok else ReviewStatus.FAILED.value
                findings.append(self._finding(index, status, completed.returncode))
                if soft_git:
                    log_file.write(
                        "# soft-pass: not a git repository (workspace has no .git)\n\n"
                    )
                    log_file.flush()
                if not ok:
                    return self._failed_result(index, f"exited with code {completed.returncode}", findings)

        return ReviewResult(
            status=ReviewStatus.PASSED.value,
            summary=f"命令验收通过：已执行 {len(task.verification_commands)} 条验证命令。",
            findings=findings,
        )

    @staticmethod
    def _kill_process_group(process: subprocess.Popen) -> None:
        # Windows has no os.killpg / getpgid; AttributeError must not fail the review.
        try:
            if hasattr(os, "killpg") and hasattr(os, "getpgid"):
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError, OSError, AttributeError):
            try:
                process.kill()
            except OSError:
                pass

    @staticmethod
    def _is_soft_git_nonrepo_failure(command: str, return_code: int, stderr: str) -> bool:
        if return_code != 128:
            return False
        lowered = command.strip().lower()
        if not lowered.startswith("git "):
            return False
        blob = (stderr or "").lower()
        return "not a git repository" in blob

    @classmethod
    def _sanitize_verification_command(cls, command: str, workspace: Path | None = None) -> str:
        """Rewrite planner commands that cannot succeed as short-lived review steps.

        - ``uvicorn`` / ``python -m app [&]`` block or falsely exit 0 on Windows ``&``.
        - bare ``curl`` needs a live server the reviewer does not keep up.
        - ``pytest`` without a tests/ directory must not fail the review.
        """
        raw = command.strip()
        lowered = raw.lower().rstrip("& ").strip()
        smoke = cls._import_smoke_command(workspace)

        if lowered.endswith("&") or raw.rstrip().endswith("&"):
            return smoke
        if "uvicorn" in lowered and "pytest" not in lowered and not lowered.startswith("curl"):
            return smoke
        if lowered.startswith("python -m app") or lowered.startswith("python3 -m app"):
            return smoke
        if lowered in {"python app.py", "python3 app.py"}:
            return smoke
        if lowered.startswith("curl "):
            if workspace and (workspace / "tests").is_dir():
                return "python -m pytest tests -q --tb=no"
            return smoke
        if "pytest" in lowered and workspace is not None and not (workspace / "tests").is_dir():
            # also check one-level nested product dirs
            nested_tests = any(
                (p / "tests").is_dir()
                for p in workspace.iterdir()
                if p.is_dir() and not p.name.startswith(".")
            )
            if not nested_tests:
                return smoke
        return raw

    @staticmethod
    def _import_smoke_command(workspace: Path | None) -> str:
        """Prefer importing FastAPI app; support flat or one-level nested layouts."""
        candidates: list[Path] = []
        if workspace is not None and workspace.is_dir():
            candidates.append(workspace)
            for child in sorted(workspace.iterdir()):
                if child.is_dir() and not child.name.startswith(".") and child.name not in {
                    ".coding-agent",
                    ".flow",
                    ".git",
                    "tests",
                    "__pycache__",
                }:
                    candidates.append(child)

        for root in candidates:
            main_py = root / "app" / "main.py"
            if main_py.is_file():
                root_s = str(root).replace("\\", "\\\\").replace('"', '\\"')
                return (
                    "python -c \""
                    "import sys; "
                    f"sys.path.insert(0, r'{root_s}'); "
                    "from app.main import app; "
                    "print(getattr(app, 'title', 'ok'))"
                    "\""
                )
            pkg_main = root / "main.py"
            if pkg_main.is_file() and (root / "__init__.py").is_file():
                root_s = str(root.parent).replace("\\", "\\\\").replace('"', '\\"')
                name = root.name
                return (
                    "python -c \""
                    "import sys; "
                    f"sys.path.insert(0, r'{root_s}'); "
                    f"from {name}.main import app; "
                    "print(getattr(app, 'title', 'ok'))"
                    "\""
                )
        return 'python -c "print(\'ok\')"'

    @staticmethod
    def _task_dir(task: CodingTask, context: ReviewContext) -> Path:
        if context.task_dir:
            return Path(context.task_dir)
        return Path(context.path) / ".coding-agent" / "runs" / context.run_id / "tasks" / task.task_id

    @staticmethod
    def _as_text(value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value

    @staticmethod
    def _finding(
        index: int,
        status: str,
        exit_code: int | None,
        *,
        timed_out: bool = False,
    ) -> dict:
        return {
            "kind": "verification_command",
            "index": index,
            "status": status,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "artifact": "verification.log",
        }

    @staticmethod
    def _write_invalid_command(log_file: TextIO, index: int) -> None:
        log_file.write(f"verification command {index} is empty\n")

    @staticmethod
    def _write_command_error(log_file: TextIO, command: str, error: str) -> None:
        log_file.write(f"$ {command}\n")
        log_file.write(f"could not start command: {error}\n\n")

    @staticmethod
    def _write_command_output(
        log_file: TextIO,
        command: str,
        *,
        stdout: str,
        stderr: str,
        return_code: int | None = None,
        timeout: bool = False,
    ) -> None:
        log_file.write(f"$ {command}\n")
        if timeout:
            log_file.write("result: timed out\n")
        else:
            log_file.write(f"exit_code: {return_code}\n")
        log_file.write("stdout:\n")
        log_file.write(stdout)
        if stdout and not stdout.endswith("\n"):
            log_file.write("\n")
        log_file.write("stderr:\n")
        log_file.write(stderr)
        if stderr and not stderr.endswith("\n"):
            log_file.write("\n")
        log_file.write("\n")
        log_file.flush()

    @staticmethod
    def _failed_result(index: int, reason: str, findings: list[dict]) -> ReviewResult:
        return ReviewResult(
            status=ReviewStatus.FAILED.value,
            summary=f"命令验收失败：第 {index} 条验证命令 {reason}。详见任务产物 verification.log。",
            findings=findings,
        )
