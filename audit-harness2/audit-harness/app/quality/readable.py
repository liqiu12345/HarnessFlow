"""Deterministic Chinese summary. Model text cannot replace these facts."""

from __future__ import annotations

from typing import Any

_CONDITION_NAMES = {
    "关键接口全部通过",
    "未放行的阻断级问题为零",
    "新出现且未放行的高危为零",
}


def build_readable(report: dict[str, Any], gate: dict[str, Any]) -> dict[str, Any]:
    api = report.get("api_validation") or {}
    review = report.get("code_review") or {}
    environment = report.get("environment") or {}
    status = gate.get("status")
    passed = int(api.get("passed_tests") or 0)
    failed = int(api.get("failed_tests") or 0)
    skipped = int(api.get("skipped_tests") or 0)
    total = passed + failed + skipped
    counts = review.get("counts") or {}
    highs = int(counts.get("high") or 0)
    mediums = int(counts.get("medium") or 0)
    lows = int(counts.get("low") or 0)
    reasons = list(gate.get("blocking_reasons") or [])
    if api.get("executed") is False:
        api_line = "接口验收尚未执行。"
    else:
        api_line = f"接口 {total} 项：通过 {passed}，未执行 {skipped}，失败 {failed}。"
    scan = review.get("scan_status")
    if scan == "success":
        scan_line = f"代码审查已完成：阻断级 {highs}，中危 {mediums}，低危 {lows}。"
    elif (review.get("semgrep") or {}).get("status") == "not_executed":
        scan_line = f"已记录高危 {highs}、中危 {mediums}、低危 {lows}，Semgrep 未执行。"
    elif scan:
        scan_line = "代码审查未完成。"
    else:
        scan_line = "本次没有代码审查结果。"
    runtime = _runtime(report, reasons)
    overview = "".join(part for part in (api_line, scan_line, runtime) if part)
    limits = _limits(gate, environment)
    if status == "pass":
        decision = "pass"
        verdict = "通过"
        headline = "本次约定的检查已通过。"
        reason = ""
    elif status == "fail" and report.get("status") in {
        "cancelled",
        "timed_out",
        "interrupted",
        "error",
    }:
        decision = "incomplete"
        verdict = "审计未完成"
        headline = "本次审计未完成。"
        reason = "查看停止原因后重新提交，不要把未执行的检查当成通过。"
    elif status == "fail":
        decision = "fail"
        verdict = "未通过"
        headline = "未通过。"
        reason = gate.get("primary_reason") or _reason(
            reasons, skipped=skipped, failed=failed, highs=int(gate.get("blocking_count", highs))
        )
    else:
        decision = "supplement"
        verdict = "还不能通过"
        headline = "还不能通过。"
        reason = gate.get("primary_reason") or _reason(
            reasons, skipped=skipped, failed=failed, highs=int(gate.get("blocking_count", highs))
        )
    notices = _notices(review) if decision != "fail" else []
    return {
        "decision": decision,
        "verdict": verdict,
        "headline": headline,
        "overview": overview,
        "runtime": runtime,
        "counts": {
            "api_total": total,
            "api_executed": api.get("executed") is not False,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "scan": scan or "",
            "high": highs,
            "medium": mediums,
            "low": lows,
        },
        "reason": reason,
        "notices": notices,
        "action": reason or headline,
        "checks": [api_line, scan_line],
        "limits": limits,
        "gate_status": status,
        "policy_schema": (report.get("project_policy") or {}).get("schema") or "audit-judgment-v1",
    }


def _limits(gate: dict[str, Any], environment: dict[str, Any]) -> list[str]:
    limits = []
    history = gate.get("history") or {}
    if history.get("status") == "not_performed":
        limits.append("这是第一次审计，没有上一份结果，不能判断问题是新增的还是已经修好的。")
    elif history.get("status") == "incomparable":
        limits.append("有上一份结果，但范围或规则不一致，这次不能比较新增或修复。")
    if (
        environment.get("mode") == "existing"
        and environment.get("deployment", {}).get("status") != "reported_match"
    ):
        limits.append("还没有确认这台已有服务跑的是不是当前代码，接口结果只对应该地址。")
    return limits


def _runtime(report: dict[str, Any], reasons: list[str]) -> str:
    blocked = {"依赖没有就绪", "服务未就绪或已退出", "缺少当前有效的服务就绪证据"}
    if blocked & set(reasons):
        return ""
    environment = report.get("environment") or {}
    facts = environment.get("facts") or {}
    ready = facts.get("service_state") == "ready" or facts.get("application_state") == "running"
    if not ready:
        return ""
    recovery = report.get("recovery") or {}
    attempts = recovery.get("attempts") or []
    if attempts:
        retry = "发生过故障重试，以最后一次结果为准"
    else:
        retry = "这次没有故障重试"
    cleanup = (environment.get("cleanup") or {}).get("status")
    if cleanup == "passed":
        tail = "环境已清理。"
    elif cleanup == "failed":
        tail = "环境没有清理干净。"
    else:
        tail = "。"
    subject = "服务已就绪"
    return f"{subject}，{retry}，{tail}" if tail != "。" else f"{subject}，{retry}。"


def _reason(reasons, *, skipped, failed, highs):
    """Compatibility for older records; new gates supply their structured primary reason."""
    if failed:
        return f"有 {failed} 个接口没有通过，需要先修复。"
    if highs:
        return "存在未放行的阻断级问题，需要先处理。"
    if skipped:
        return f"有 {skipped} 个接口未执行，不能计为通过。"
    return next((r for r in reasons if r not in _CONDITION_NAMES), "必需检查尚未完成。")


def _notices(review):
    # Preserve scanner wording; do not create a second secret detector from keywords.
    return [
        f"另外发现：{item.get('file')}:{item.get('line')} "
        f"{item.get('message', '')}（非阻断项，建议核查）"
        for item in (review.get("findings") or [])
        if item.get("severity") == "medium"
    ][:2]


def delivery_record(report: dict[str, Any]) -> dict[str, str]:
    """Check conclusion saved before any model call. The model cannot change it."""
    quality = report.get("quality") or {}
    saved: dict[str, str] = {}
    gate = (quality.get("gate") or {}).get("status")
    verdict = (quality.get("readable") or {}).get("verdict")
    if isinstance(gate, str) and gate:
        saved["gate_status"] = gate
    if isinstance(verdict, str) and verdict:
        saved["delivery_verdict"] = verdict
    return saved


def conclusion_binding(report):
    """Bind the published verdict to facts, without volatile reporting timestamps."""
    import hashlib
    import json

    facts = {
        key: report.get(key)
        for key in (
            "status",
            "api_validation",
            "code_review",
            "environment",
            "trusted_evidence",
            "project_policy",
            "dispositions",
            "local_checks",
            "error",
        )
    }
    cleanup = (report.get("execution") or {}).get("cleanup") or {}
    facts["cleanup"] = {key: cleanup.get(key) for key in ("status", "errors", "deleted")}
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()


def conclusion_snapshot(report):
    quality = report.get("quality") or {}
    return {
        "binding": conclusion_binding(report),
        "gate": quality.get("gate", {}),
        "readable": quality.get("readable", {}),
    }
