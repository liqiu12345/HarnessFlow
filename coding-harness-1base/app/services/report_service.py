from __future__ import annotations

import json
from pathlib import Path

from app.core.config import settings
from app.models.run import Run
from app.models.task import Task
from app.utils.redaction import redact_data, redact_text
from app.utils.text import truncate_text

_STATUS_ZH = {
    "PENDING": "等待中",
    "RUNNING": "运行中",
    "SUCCESS": "成功",
    "FAILED": "失败",
    "SKIPPED": "已跳过",
    "PASSED": "通过",
    "create": "新建项目",
    "update": "更新项目",
    "requirement": "需求驱动",
    "audit-report": "审计报告驱动",
}


def _zh(value: object | None) -> str:
    if value is None:
        return ""
    text = str(value)
    return _STATUS_ZH.get(text, text)


class ReportService:
    def generate(self, run: Run, tasks: list[Task], run_dir: Path) -> Path:
        lines = [
            "# Coding Agent 运行报告",
            "",
            f"- 运行 ID：{run.id}",
            f"- 状态：{_zh(run.status)}",
            f"- 命令：{_zh(run.command)}",
            f"- 路径：{run.path}",
            f"- 需求：{self._summary(run.requirement)}",
            f"- 错误：{self._summary(run.error_message) or '无'}",
            "",
            "## 安全说明",
            "",
            "验证命令会在目标项目目录中，以当前用户本地权限、shell 兼容模式执行。"
            "运行前请确认命令可信；本工具不会自动 push 到远程仓库。",
            "",
        ]
        lines.extend(self._plan_section(run_dir))
        lines.extend(self._git_section(run_dir))
        lines.extend(self._audit_section(run_dir))
        lines.extend(["## 任务列表", ""])
        for task in tasks:
            attempts = self._load_attempts(run_dir, task.id)
            lines.extend(
                [
                    f"### {task.order_index}. {redact_text(task.title)}",
                    "",
                    f"- 任务 ID：{task.id}",
                    f"- 状态：{_zh(task.status)}",
                    f"- 审查结果：{_zh(task.review_status) or '无'}",
                    f"- 审查摘要：{self._summary(task.review_summary) or '无'}",
                    f"- 审查发现：{self._summary(json.dumps(redact_data(task.review_findings or []), ensure_ascii=False)) or '无'}",
                    f"- 执行摘要：{self._summary(task.summary) or '无'}",
                    f"- 错误：{self._summary(task.error_message) or '无'}",
                ]
            )
            if attempts:
                max_attempts = attempts[-1].get("max_attempts", len(attempts))
                lines.append(f"- 尝试次数：{len(attempts)} / {max_attempts}")
                for attempt in attempts:
                    lines.append(
                        "- 第 "
                        f"{attempt.get('attempt')} 次："
                        f"结果={_zh(attempt.get('outcome'))}；"
                        f"执行器成功={attempt.get('executor_success')}；"
                        f"审查={_zh(attempt.get('review_status'))}；"
                        f"原因={self._summary(attempt.get('failure_summary') or attempt.get('review_summary', '')) or '无'}"
                    )
            lines.append("")
        report_path = run_dir / "report.md"
        report_path.write_text(redact_text("\n".join(lines)), encoding="utf-8")
        return report_path

    @staticmethod
    def _load_attempts(run_dir: Path, task_id: str) -> list[dict]:
        attempts_path = run_dir / "tasks" / task_id / "attempts.json"
        if not attempts_path.exists():
            return []
        try:
            payload = json.loads(attempts_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        attempts = payload.get("attempts") if isinstance(payload, dict) else None
        return [item for item in attempts if isinstance(item, dict)] if isinstance(attempts, list) else []

    @staticmethod
    def _summary(value: object | None) -> str:
        return truncate_text(redact_text(value), settings.retry_feedback_max_chars)

    def _git_section(self, run_dir: Path) -> list[str]:
        before = self._load_json(run_dir / "git_before.json")
        after = self._load_json(run_dir / "git_after.json")
        commit = self._load_json(run_dir / "git_commit.json")
        if not before and not after:
            return []
        lines = ["## Git 安全检查", ""]
        lines.extend(self._format_git_snapshot("执行前", before))
        lines.extend(self._format_git_snapshot("执行后", after))
        if commit:
            lines.append(f"- 本地提交说明：{self._summary(commit.get('message'))}")
            if commit.get("commit_id"):
                lines.append(f"- 提交 ID：{commit['commit_id']}")
        lines.append("")
        return lines

    def _plan_section(self, run_dir: Path) -> list[str]:
        plan = self._load_json(run_dir / "plan.json")
        if not plan:
            return []
        raw_tasks = plan.get("tasks")
        task_count = len(raw_tasks) if isinstance(raw_tasks, list) else 0
        lines = ["## 计划", ""]
        lines.extend(
            [
                f"- 策略：{self._summary(plan.get('strategy_name'))}",
                f"- 来源：{_zh(plan.get('source_type'))}",
                f"- 输入摘要：{self._summary(plan.get('source_summary'))}",
                f"- 计划任务数：{task_count}",
                f"- 是否截断：{'是' if plan.get('truncated') else '否'}",
            ]
        )
        if plan.get("truncation_reason"):
            lines.append(f"- 截断原因：{self._summary(plan.get('truncation_reason'))}")
        lines.append("")
        return lines

    def _audit_section(self, run_dir: Path) -> list[str]:
        plan = self._load_json(run_dir / "plan.json")
        if plan.get("source_type") != "audit-report":
            return []
        total = int(plan.get("audit_total_items") or 0)
        unprocessed = plan.get("unprocessed_audit_items") or []
        if not isinstance(unprocessed, list):
            unprocessed = []
        processed = max(0, total - len(unprocessed))
        range_text = "; ".join(
            f"[{item.get('severity', 'medium')}] {item.get('title', '')}"
            for item in unprocessed
            if isinstance(item, dict)
        )
        lines = ["## 审计覆盖", ""]
        lines.append(f"- 已处理审计项：{processed} / {total}")
        lines.append(f"- 未处理审计项：{len(unprocessed)}")
        if unprocessed:
            lines.append(f"- 未处理范围：{self._summary(range_text)}")
        lines.append("")
        return lines

    def _format_git_snapshot(self, label: str, snapshot: dict) -> list[str]:
        if not snapshot:
            return []
        if not snapshot.get("is_repository"):
            return [f"- {label}：不是 Git 仓库"]
        files = snapshot.get("affected_files") or []
        files_text = ", ".join(str(item) for item in files) or "无"
        if snapshot.get("files_truncated"):
            files_text += "，…[已截断]"
        dirty = "是" if snapshot.get("dirty") else "否"
        return [
            f"- {label} 分支：{snapshot.get('branch') or 'detached'}",
            f"- {label} 工作区有未提交改动：{dirty}",
            f"- {label} Diff 摘要：{self._summary(snapshot.get('diff_summary')) or '无'}",
            f"- {label} 可能影响文件：{self._summary(files_text)}",
        ]

    @staticmethod
    def _load_json(path: Path) -> dict:
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}
