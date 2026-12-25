"""Run the frozen review set with the pre-migration scanner and the current audit path."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from app.code_review.merge import merge_findings
from app.code_review.migration import disabled_ast_rules, semgrep_to_ast
from app.code_review.scanner import CodeReviewScanner
from app.code_review.semgrep_adapter import scan_files
from app.core.config import get_settings
from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider
from app.schemas.audit import AuditCreateRequest
from app.services.code_review_service import CodeReviewService

from eval.runner.common import ROOT, append_raw, now, resolve, write_json

_MODEL_MISSING = "没有配置真实审查模型，不能用假模型代替"


def run_review(run_dir: Path, experiment: dict[str, Any], cases: list[dict[str, Any]]) -> None:
    timing: dict[str, Any] = {"groups": {}}
    for group in experiment["groups"]:
        mode = group["mode"]
        if mode == "ast_current":
            timing["groups"][group["name"]] = _run_ast_group(run_dir, group["name"], cases, disabled=set())
        elif mode == "semgrep_current":
            timing["groups"][group["name"]] = _run_current_group(run_dir, group["name"], cases)
        elif mode == "static_on_patch":
            timing["groups"][group["name"]] = _run_patch_group(run_dir, group["name"], cases, call_model=False)
        elif mode == "change_llm":
            if not _model_configured():
                for case in cases:
                    _not_executed(run_dir, case, group["name"], _MODEL_MISSING)
                timing["groups"][group["name"]] = {"wall_clock_ms": 0, "status": "not_executed"}
            else:
                timing["groups"][group["name"]] = _run_patch_group(run_dir, group["name"], cases, call_model=True)
        else:
            for case in cases:
                _not_executed(run_dir, case, group["name"], "该组没有可执行的扫描方式")
            timing["groups"][group["name"]] = {"wall_clock_ms": 0, "status": "not_executed"}
    if experiment.get("contrast"):
        timing["contrast"] = _run_contrast(run_dir)
    write_json(run_dir / "scan_timing.json", timing)


def _model_configured() -> bool:
    settings = get_settings()
    return bool(settings.llm_api_key and settings.llm_model)


def _run_patch_group(run_dir: Path, group: str, cases: list[dict[str, Any]], *, call_model: bool) -> dict[str, Any]:
    settings = get_settings()
    service = CodeReviewService(
        settings=settings,
        llm_provider=OpenAICompatibleLlmProvider(settings) if call_model else None,
    )
    started = time.monotonic()

    async def _run_all() -> None:
        for case in cases:
            await _review_patch_case(run_dir, group, case, service, call_model=call_model)

    asyncio.run(_run_all())
    return {
        "wall_clock_ms": _elapsed(started),
        "status": "completed" if not call_model else "needs_review",
        "engine": "code_review_service",
        "model": settings.llm_model if call_model else None,
    }


async def _review_patch_case(run_dir: Path, group: str, case: dict[str, Any], service: CodeReviewService, *, call_model: bool) -> None:
    started = time.monotonic()
    patch_text = case.get("patch")
    patch_path = resolve(patch_text) if patch_text else None
    if patch_path is None or not patch_path.is_file():
        _not_executed(run_dir, case, group, "缺少合法 patch")
        return
    patch = patch_path.read_text(encoding="utf-8")
    audit_root = run_dir / "artifacts" / group / case["case_id"]
    audit_root.mkdir(parents=True, exist_ok=True)
    request = AuditCreateRequest(
        requester_id="eval",
        repo=case["source_files"][0],
        audit_mode="change",
        llm_policy="disabled",
        base_commit="f1291485808b66e20ddb6b01b10dc71b3df8c8ba",
        patch=patch,
        api_document_markdown="eval",
    )
    result, _, _ = await service.review(workspace=ROOT, audit_root=audit_root, request=request)
    semgrep_status = result.semgrep.get("status")
    llm = {
        "called": bool(call_model and result.llm_review.enabled and not result.llm_review.warning),
        "enabled": result.llm_review.enabled,
        "model": result.llm_review.model,
        "temperature": service.settings.llm_temperature,
        "warning": result.llm_review.warning,
        "skipped_reason": result.llm_review.skipped_reason,
        "calls": result.llm_review.calls,
        "files": result.llm_review.files,
        "dropped": len(result.llm_review.dropped),
    }
    if semgrep_status != "success":
        append_raw(
            run_dir,
            _row(
                case,
                group,
                "error",
                [],
                _elapsed(started),
                error=result.semgrep.get("reason") or semgrep_status,
                reason=result.semgrep.get("reason") or semgrep_status,
                llm=llm,
            ),
        )
        return
    if call_model and not result.llm_review.enabled:
        _not_executed(run_dir, case, group, result.llm_review.skipped_reason or _MODEL_MISSING)
        return
    if call_model and result.llm_review.warning:
        append_raw(
            run_dir,
            _row(
                case,
                group,
                "error",
                result.findings,
                _elapsed(started),
                error=result.llm_review.warning,
                reason=result.llm_review.warning,
                files_scanned=result.scanned_files,
                llm=llm,
            ),
        )
        return
    status = "needs_review" if call_model else "completed"
    reason = "模型发现待复核，不自动计入检出率或误报率" if call_model else None
    append_raw(
        run_dir,
        _row(
            case,
            group,
            status,
            result.findings,
            _elapsed(started),
            reason=reason,
            files_scanned=result.scanned_files,
            rule_count=result.deterministic_rule_count,
            semgrep_status=semgrep_status,
            llm=llm,
        ),
    )


def _run_ast_group(run_dir: Path, group: str, cases: list[dict[str, Any]], disabled: set[str]) -> dict[str, Any]:
    scanner = CodeReviewScanner(disabled_rules=disabled)
    started = time.monotonic()
    for case in cases:
        _scan_case(run_dir, group, case, scanner, semgrep_by_file=None, semgrep_status=None)
    return {"wall_clock_ms": _elapsed(started), "status": "completed", "engine": "ast"}


def _run_current_group(run_dir: Path, group: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    started = time.monotonic()
    files = _unique_files(cases)
    semgrep_started = time.monotonic()
    semgrep_result = scan_files(ROOT, files)
    semgrep_ms = _elapsed(semgrep_started)
    by_file: dict[str, list] = {}
    for finding in semgrep_result["findings"]:
        by_file.setdefault(finding.file, []).append(finding)
    failed = _failed_names(semgrep_result["errors"])
    scanner = CodeReviewScanner(disabled_rules=disabled_ast_rules())
    for case in cases:
        names = {Path(item).name for item in case["source_files"]}
        if semgrep_result["status"] in {"failed", "not_executed", "unsupported"}:
            _not_executed(
                run_dir,
                case,
                group,
                semgrep_result["reason"] or semgrep_result["status"],
                status="error" if semgrep_result["status"] == "failed" else "not_executed",
            )
            continue
        if names & failed:
            append_raw(
                run_dir,
                _row(
                    case,
                    group,
                    "error",
                    [],
                    0,
                    error="该文件没有被 Semgrep 成功解析",
                ),
            )
            continue
        _scan_case(run_dir, group, case, scanner, by_file, semgrep_result)
    return {
        "wall_clock_ms": _elapsed(started),
        "semgrep_ms": semgrep_ms,
        "status": semgrep_result["status"],
        "reason": semgrep_result["reason"],
        "engine": semgrep_result["engine"],
        "zero_findings_means_clean": semgrep_result["zero_findings_means_clean"],
    }


def _scan_case(run_dir, group, case, scanner, semgrep_by_file, semgrep_status) -> None:
    started = time.monotonic()
    files = [resolve(item) for item in case["source_files"]]
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        append_raw(run_dir, _row(case, group, "error", [], 0, error=f"missing files: {missing}"))
        return
    ast_findings = scanner.scan(ROOT, files)
    semgrep_findings = []
    if semgrep_by_file is not None:
        for path in files:
            semgrep_findings.extend(semgrep_by_file.get(str(path.relative_to(ROOT)), []))
        findings = merge_findings(ast_findings, semgrep_findings, semgrep_to_ast())
    else:
        findings = ast_findings
    append_raw(
        run_dir,
        _row(
            case,
            group,
            "completed",
            findings,
            _elapsed(started),
            files_scanned=[str(path.relative_to(ROOT)) for path in files],
            rule_count=scanner.rule_count,
            semgrep_status=None if semgrep_status is None else semgrep_status["status"],
        ),
    )


def _run_contrast(run_dir: Path) -> dict[str, Any]:
    contrast_root = ROOT / "eval" / "sources" / "contrast"
    files = sorted(contrast_root.glob("*.py"))
    started = time.monotonic()
    semgrep_result = scan_files(ROOT, files)
    scanner = CodeReviewScanner()
    ast_findings = scanner.scan(ROOT, files)
    payload = {
        "status": semgrep_result["status"],
        "reason": semgrep_result["reason"],
        "wall_clock_ms": _elapsed(started),
        "semgrep": [
            {"rule_id": item.rule_id, "file": item.file, "line": item.line}
            for item in semgrep_result["findings"]
        ],
        "ast": [
            {"rule_id": item.rule_id, "file": item.file, "line": item.line}
            for item in ast_findings
        ],
    }
    write_json(run_dir / "contrast.json", payload)
    return {"wall_clock_ms": payload["wall_clock_ms"], "status": payload["status"]}


def _unique_files(cases: list[dict[str, Any]]) -> list[Path]:
    seen: list[Path] = []
    known: set[Path] = set()
    for case in cases:
        for item in case["source_files"]:
            path = resolve(item)
            if path not in known:
                known.add(path)
                seen.append(path)
    return seen


def _failed_names(errors: list[Any]) -> set[str]:
    names: set[str] = set()
    for item in errors:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("path") or item.get("message") or "")
        names.add(Path(raw).name)
    return {name for name in names if name}


def _not_executed(run_dir: Path, case: dict[str, Any], group: str, reason: str, status: str = "not_executed") -> None:
    append_raw(run_dir, _row(case, group, status, [], 0, error=reason, reason=reason))


def _row(
    case: dict[str, Any],
    group: str,
    status: str,
    findings,
    duration_ms: int,
    *,
    error: str | None = None,
    reason: str | None = None,
    files_scanned: list[str] | None = None,
    rule_count: int | None = None,
    semgrep_status: str | None = None,
    llm: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "case_id": case["case_id"],
        "group": group,
        "attempt": 1,
        "status": status,
        "source": case.get("source"),
        "label_scope": case.get("label_scope"),
        "expected_safe": case.get("expected_safe"),
        "files_expected": case.get("source_files"),
        "files_scanned": files_scanned or [],
        "rule_count": rule_count,
        "semgrep_status": semgrep_status,
        "findings": [
            {
                "rule_id": item.rule_id,
                "corresponds_to": item.corresponds_to,
                "file": item.file,
                "line": item.line,
                "severity": item.severity,
                "category": item.category,
                "evidence": item.evidence,
                "finding_id": item.finding_id,
                "review_level": item.review_level,
            }
            for item in findings
        ],
        "started_at": now(),
        "ended_at": now(),
        "duration_ms": duration_ms,
        "error": error,
        "reason": reason,
        "llm": llm,
    }


def _elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
