"""Project policy gate for a completed full-audit comparison."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

WAIVED = {"false_positive", "risk_accepted"}
NEW_CHANGES = {"new", "recurrence"}
CURRENT_JUDGMENT = "current_checks"


def evaluate_project_gate(
    *,
    audit_id: str,
    policy: dict[str, Any],
    comparison: dict[str, Any] | None,
    dispositions: list[dict[str, Any]],
    api_results: list[dict[str, Any]],
    api_executed: bool,
    scan_status: str | None,
    evidence_path: str | None,
    semgrep: dict | None = None,
    service_started: bool | None = True,
    dependency_ready: bool = True,
    now: datetime | None = None,
    environment: dict | None = None,
    local_checks: list | None = None,
    trusted_evidence: dict | None = None,
    execution_status: str | None = None,
    execution: dict | None = None,
    current_findings: list[dict] | None = None,
) -> dict[str, Any]:
    """Return pass, fail, or inconclusive with the policy version and evidence."""
    moment = now or datetime.now(UTC)
    version = policy.get("version")
    policy_id = policy.get("policy_id")
    comparison = comparison or {}
    comparable = bool(comparison.get("comparable"))
    baseline_id = comparison.get("baseline_audit_id")
    scan_ok = scan_status == "success"
    current = policy.get("judgment") == CURRENT_JUDGMENT
    items = comparison.get("items") or []
    blocking = (
        _current_blocking(
            current_findings
            if current_findings is not None
            else [
                item
                for item in items
                if item.get("change") not in {"verified_fixed", "unverified_gone"}
            ],
            dispositions,
            moment,
        )
        if current
        else _blocking(items, dispositions, moment)
    )
    api_ok, api_evidence = _api(api_results)
    evidence = [
        {
            "audit_id": audit_id,
            "fingerprint": item.get("fingerprint") or item.get("rule_id"),
            "artifact_path": evidence_path,
        }
        for item in blocking
    ]
    evidence.extend(api_evidence)
    if not evidence:
        evidence.append({"audit_id": audit_id, "artifact_path": evidence_path})

    conditions = [
        {
            "name": "未放行的阻断级问题为零" if current else "新出现且未放行的高危为零",
            "actual": len(blocking),
            "satisfied": len(blocking) == 0,
        },
        {
            "name": "关键接口全部通过",
            "actual": api_ok,
            "satisfied": api_ok is True,
        },
    ]
    execution_failures = []
    history_checks = (
        ((True, ""), (True, ""))
        if current
        else (
            (bool(baseline_id), "缺少可比较的审计基线"),
            (comparable, "审查结果无法与基线比较"),
        )
    )
    semgrep = semgrep or {}
    scan_reason = "代码审查尚未完成"
    if semgrep.get("status") in {"not_executed", "failed", "partial", "unsupported"}:
        scan_reason = "Semgrep 扫描未取得完整结果"
        if semgrep.get("reason"):
            scan_reason += "（" + semgrep["reason"] + "）"
    missing = [
        reason
        for satisfied, reason in (
            *history_checks,
            (scan_ok, scan_reason),
            (api_executed, "接口验收尚未执行"),
        )
        if reason and not satisfied
    ]
    if current and baseline_id and not comparable:
        history = {
            "status": "incomparable",
            "reason": comparison.get("incomparable_reason") or "审查结果无法与基线比较",
        }
    elif current and baseline_id and comparable:
        history = {"status": "compared", "baseline_audit_id": baseline_id}
    elif current:
        history = {"status": "not_performed", "reason": "没有指定可比较的审计基线"}
    else:
        history = {"status": "legacy"}
    if api_executed and not api_results:
        missing.append("未取得接口逐项结果")
    incomplete = bool(missing)
    if any(item.get("skipped") for item in api_results):
        if any(not item.get("passed") and not item.get("skipped") for item in api_results):
            execution_failures.append("接口验收失败")
        else:
            incomplete = True
            missing.append("部分接口因没有可用查询数据未执行")
    if service_started is None:
        incomplete = True
        missing.append("缺少当前有效的服务就绪证据")
    elif not service_started:
        execution_failures.append("服务未就绪或已退出")
    if not dependency_ready:
        execution_failures.append("依赖没有就绪")
    environment = environment or {}
    if environment.get("mode") == "existing":
        if (not current or policy.get("require_verified_deployment")) and environment.get(
            "deployment", {}
        ).get("status") != "reported_match":
            missing.append("目标部署与本次代码的对应关系尚未确认")
        require_local = (not current) or bool(policy.get("require_skipped_local_checks"))
        if local_checks and require_local:
            missing.append("本地检查未执行，缺少本次交付证据")
    if environment.get("provider") == "compose":
        if (not current or policy.get("require_verified_deployment")) and environment.get(
            "deployment", {}
        ).get("status") != "built_from_snapshot":
            missing.append("预构建镜像与本次代码的对应关系尚未确认")
    cleanup_failed = environment.get("cleanup", {}).get("status") == "failed"
    if cleanup_failed:
        execution_failures.append("任务资源或测试数据清理失败")
    scoped_environment = (
        environment.get("provider") == "compose" or environment.get("mode") == "existing"
    )
    if scoped_environment and api_executed and api_results and api_ok is False:
        execution_failures.append("关键接口验收失败")
    if environment.get("provider") == "compose" or environment.get("mode") == "existing":
        incomplete = incomplete or not api_results
    if trusted_evidence:
        if trusted_evidence.get("state") == "invalid":
            execution_failures.append("可信验收证据无效")
        elif trusted_evidence.get("state") != "verified":
            incomplete = True
            missing.append("可信验收证据尚未完成")
    if execution_status in {"cancelled", "timed_out", "interrupted", "error"}:
        execution_failures.append("本次任务未完成有效审计：" + execution_status)
    elif execution_status in {"queued", "running", "retrying"}:
        incomplete = True
        missing.append("任务尚未完成")
    if execution and execution.get("cleanup", {}).get("status") == "failed":
        execution_failures.append("任务运行资源回收失败")
    if execution_failures:
        status = "fail"
    elif current and (blocking or api_ok is False):
        status = "fail"
    elif incomplete or missing:
        status = "inconclusive"
    elif all(item["satisfied"] for item in conditions):
        status = "pass"
    else:
        status = "fail"
    blocking_reasons = []
    if status != "pass":
        blocking_reasons.extend(execution_failures)
        blocking_reasons.extend(missing)
        blocking_reasons.extend(item["name"] for item in conditions if not item["satisfied"])
    primary_reason = (
        execution_failures[0]
        if execution_failures
        else "当前范围内存在未放行的阻断级问题"
        if blocking
        else "关键接口验收未通过"
        if api_ok is False
        else missing[0]
        if missing
        else ""
    )
    return {
        "primary_reason": primary_reason,
        "blocking_count": len(blocking),
        "status": status,
        "policy_id": policy_id,
        "policy_version": version,
        "conditions": conditions,
        "evidence": evidence,
        "blocking_reasons": blocking_reasons,
        "reasons": [item["name"] for item in conditions],
        "required_actions": [],
        "history": history,
        "judgment": policy.get("judgment") or "new_only",
    }


def _current_blocking(
    items: list[dict[str, Any]],
    dispositions: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """Every unwaived high finding in the supplied scope blocks the current check."""
    waived = {item["fingerprint"] for item in dispositions if disposition_active(item, now)}
    return [
        item
        for item in items
        if item.get("severity") == "high" and item.get("fingerprint") not in waived
    ]


def disposition_active(record: dict[str, Any], now: datetime) -> bool:
    """A waiver counts only inside its expiry and with a reason."""
    if record.get("status") not in WAIVED:
        return False
    if not record.get("reason") or record.get("expires_at") is None:
        return False
    expires = record["expires_at"]
    if isinstance(expires, str):
        expires = datetime.fromisoformat(expires)
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires > now


def _blocking(
    items: list[dict[str, Any]],
    dispositions: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    waived = {item["fingerprint"] for item in dispositions if disposition_active(item, now)}
    blocking = []
    for item in items:
        if item.get("severity") != "high":
            continue
        change = item.get("change")
        presence = item.get("baseline_presence")
        appeared = change in NEW_CHANGES or (
            change == "persistent" and presence == "since_baseline"
        )
        if not appeared:
            continue
        if item.get("fingerprint") in waived:
            continue
        blocking.append(item)
    return blocking


def _api(results: list[dict[str, Any]]) -> tuple[bool | None, list[dict[str, Any]]]:
    critical = [item for item in results if item.get("critical")]
    selected = critical or results
    if not selected:
        return True, []
    evidence = [
        {"test_name": item.get("name"), "passed": bool(item.get("passed"))} for item in selected
    ]
    if any(not item.get("passed") and not item.get("skipped") for item in selected):
        return False, evidence
    if any(item.get("skipped") for item in selected):
        return None, evidence
    return all(item.get("passed") for item in selected), evidence
