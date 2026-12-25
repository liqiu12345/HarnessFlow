"""Code review service combining deterministic rules and patch-level LLM review."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from app.code_review.context_review import review_change_async
from app.code_review.fingerprint import stamp
from app.code_review.merge import merge_findings
from app.code_review.migration import disabled_ast_rules, semgrep_to_ast
from app.code_review.models import CodeReviewResult, LlmReviewMeta
from app.code_review.patch_scope import extract_python_files_from_patch
from app.code_review.scanner import CodeReviewScanner
from app.code_review.semgrep_adapter import scan_files
from app.core.config import Settings
from app.providers.llm.base import LlmProvider
from app.schemas.audit import AuditCreateRequest
from app.utils.time import utc_now


class CodeReviewService:
    """Run review checks and write standalone review artifacts."""

    def __init__(
        self,
        *,
        settings: Settings,
        llm_provider: LlmProvider | None = None,
        scanner: CodeReviewScanner | None = None,
    ):
        self.settings = settings
        self.llm_provider = llm_provider
        self.scanner = scanner or CodeReviewScanner(disabled_rules=disabled_ast_rules())
        self.logger = logging.getLogger("audit_harness.audit")

    async def review(
        self,
        *,
        workspace: Path,
        audit_root: Path,
        request: AuditCreateRequest,
    ) -> tuple[CodeReviewResult, Path, Path]:
        """Run deterministic review and optional change-mode LLM patch review."""
        scoped_files = (
            extract_python_files_from_patch(request.patch)
            if request.audit_mode == "change"
            else None
        )
        files = self.scanner.collect_files(workspace, scoped_files=scoped_files)
        result = CodeReviewResult(
            audit_mode=request.audit_mode,
            scanned_files=[self._relative(path, workspace) for path in files],
            deterministic_rule_count=self.scanner.rule_count,
        )
        if request.audit_mode == "change" and request.patch and not files:
            result.warnings.append("change patch contains no existing Python files to scan")

        ast_findings = await asyncio.to_thread(self.scanner.scan, workspace, files)
        semgrep_result = await asyncio.to_thread(scan_files, workspace, files)
        result.semgrep = {
            "status": semgrep_result["status"],
            "reason": semgrep_result["reason"],
            "engine": semgrep_result["engine"],
            "zero_findings_means_clean": semgrep_result["zero_findings_means_clean"],
        }
        result.warnings.extend(semgrep_result["warnings"])
        result.findings.extend(
            merge_findings(ast_findings, semgrep_result["findings"], semgrep_to_ast())
        )
        if request.audit_mode == "change":
            await self._review_patch_with_llm(result, request, workspace)
        else:
            result.llm_review = LlmReviewMeta(
                enabled=False,
                skipped_reason="full mode disables LLM patch review",
                model=self.settings.llm_model,
            )
        for finding in result.findings:
            stamp(finding)

        json_path = audit_root / "code_review_result.json"
        markdown_path = audit_root / "code_review_report.md"
        await asyncio.to_thread(
            json_path.write_text,
            json.dumps(result.to_summary(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        await asyncio.to_thread(
            markdown_path.write_text,
            self.render_markdown(result),
            encoding="utf-8",
        )
        self.logger.info(
            "CODE_REVIEW_DONE | mode=%s | files=%s | findings=%s | llm_enabled=%s",
            request.audit_mode,
            len(result.scanned_files),
            result.counts["total"],
            result.llm_review.enabled,
        )
        return result, json_path, markdown_path

    async def _review_patch_with_llm(
        self,
        result: CodeReviewResult,
        request: AuditCreateRequest,
        workspace: Path,
    ) -> None:
        """Ask an LLM to review only the submitted patch in change mode."""
        if self.llm_provider is None:
            result.llm_review = LlmReviewMeta(
                enabled=False,
                skipped_reason="LLM provider is not configured",
                model=self.settings.llm_model,
            )
            return
        if not self.settings.llm_api_key or not self.settings.llm_model:
            result.llm_review = LlmReviewMeta(
                enabled=False,
                skipped_reason="LLM_API_KEY or LLM_MODEL is not configured",
                model=self.settings.llm_model,
            )
            return

        try:
            meta, findings, suggestions = await review_change_async(
                workspace=workspace,
                request=request,
                settings=self.settings,
                llm=self.llm_provider,
            )
        except Exception as exc:  # noqa: BLE001 - review must not fail the audit.
            result.llm_review = LlmReviewMeta(enabled=True, model=self.settings.llm_model)
            result.llm_review.warning = f"{type(exc).__name__}: {exc}"
            result.warnings.append(f"LLM patch review skipped after error: {exc}")
            self.logger.warning(
                "CODE_REVIEW_LLM_FAILED | error_type=%s | error=%s",
                type(exc).__name__,
                exc,
            )
            return
        result.llm_review = meta
        if meta.warning:
            result.warnings.append(f"LLM patch review skipped after error: {meta.warning}")
            return
        result.findings.extend(findings)
        result.test_suggestions.extend(suggestions)

    def render_markdown(self, result: CodeReviewResult) -> str:
        """Render the standalone code review report."""
        counts = result.counts
        lines = [
            "# Code Review 报告",
            "",
            "## 概览",
            "",
            "| 字段 | 值 |",
            "| --- | --- |",
            f"| 生成时间 | `{utc_now()}` |",
            f"| 审计模式 | `{result.audit_mode}` |",
            f"| 扫描文件数 | {len(result.scanned_files)} |",
            f"| 确定性规则数 | {result.deterministic_rule_count} |",
            f"| LLM Patch Review | `{result.llm_review.enabled}` |",
            f"| LLM 跳过原因 | `{result.llm_review.skipped_reason or ''}` |",
            f"| Finding 总数 | {counts['total']} |",
            f"| 高危 | {counts['high']} |",
            f"| 中危 | {counts['medium']} |",
            f"| 低危 | {counts['low']} |",
            "",
            "## 扫描范围",
            "",
        ]
        if result.scanned_files:
            lines.extend(f"- `{item}`" for item in result.scanned_files)
        else:
            lines.append("- 无 Python 文件进入 review 范围")
        lines.append("")

        if result.warnings:
            lines.extend(["## 警告", ""])
            lines.extend(f"- {self._escape(item)}" for item in result.warnings)
            lines.append("")

        lines.extend(["## Review Findings", ""])
        if not result.findings:
            if result.semgrep.get("status") not in {None, "", "success"}:
                lines.extend(
                    [
                        "本次没有可展示的问题记录。Semgrep 没有成功完成，不能据此认为代码没有问题。",
                        "",
                    ]
                )
            else:
                lines.extend(["暂无发现。", ""])
        else:
            lines.extend(
                [
                    "| 严重级别 | 来源 | 规则 | 文件 | 行号 | 问题 | 建议 |",
                    "| --- | --- | --- | --- | ---: | --- | --- |",
                ]
            )
            for item in sorted(
                result.findings,
                key=lambda finding: (
                    {"high": 0, "medium": 1, "low": 2}[finding.severity],
                    finding.file,
                    finding.line,
                ),
            ):
                lines.append(
                    "| "
                    f"`{item.severity}` | "
                    f"`{item.source}` | "
                    f"`{item.rule_id}` | "
                    f"`{self._escape(item.file)}` | "
                    f"{item.line} | "
                    f"{self._escape(item.message)} | "
                    f"{self._escape(item.suggestion)} |"
                )
            lines.append("")

        if result.test_suggestions:
            lines.extend(["## 建议补充测试", ""])
            lines.extend(f"- {self._escape(item)}" for item in result.test_suggestions)
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _relative(path: Path, root: Path) -> str:
        """Format file paths relative to the audited project root."""
        try:
            return str(path.relative_to(root))
        except ValueError:
            return str(path)

    @staticmethod
    def _escape(value: Any) -> str:
        """Escape Markdown table-breaking characters."""
        return str(value or "").replace("|", "\\|").replace("\n", " ")

