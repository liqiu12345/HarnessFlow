"""Classify finding fingerprints between two full scans."""

from __future__ import annotations

from typing import Any


SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}


def compare_scans(
    *,
    current: dict[str, Any],
    previous: dict[str, Any] | None,
    baseline_fingerprints: set[str] | None,
    previously_fixed: set[str],
    baseline_audit_id: str | None,
    baseline_ruleset_hash: str | None = None,
) -> dict[str, Any]:
    """Return change labels for a full scan, or baseline positions for a change scan."""
    if current.get("audit_mode") == "change":
        return _compare_change(
            current,
            baseline_fingerprints=baseline_fingerprints,
            baseline_audit_id=baseline_audit_id,
            baseline_ruleset_hash=baseline_ruleset_hash,
        )
    if current.get("audit_mode") != "full":
        return _header(
            baseline_audit_id,
            None,
            comparable=False,
            reason="未知审计方式",
            items=[],
        )
    if previous and previous.get("ruleset_hash") != current.get("ruleset_hash"):
        return _header(
            baseline_audit_id,
            previous.get("audit_id"),
            comparable=False,
            reason="规则集变化",
            items=[],
        )

    current_findings = _by_fingerprint(current.get("findings") or [])
    if previous is None:
        items = [
            _item(finding, change=None, reason=None, baseline_fingerprints=baseline_fingerprints, comparable=True)
            for finding in current_findings.values()
        ]
        return _header(baseline_audit_id, None, True, None, items)

    previous_findings = _by_fingerprint(previous.get("findings") or [])
    enabled = set(current.get("enabled_rules") or [])
    scanned = {_norm(path) for path in current.get("scanned_files") or []}
    excluded = {_norm(path) for path in current.get("excluded_files") or []}
    scan_ok = current.get("scan_status") == "success"
    items: list[dict[str, Any]] = []
    for fingerprint_id in sorted(set(current_findings) | set(previous_findings)):
        now = current_findings.get(fingerprint_id)
        before = previous_findings.get(fingerprint_id)
        source = now or before
        change, reason = _change(
            fingerprint_id=fingerprint_id,
            now=now,
            before=before,
            scan_ok=scan_ok,
            enabled=enabled,
            scanned=scanned,
            excluded=excluded,
            previously_fixed=previously_fixed,
        )
        items.append(
            _item(
                source,
                change=change,
                reason=reason,
                baseline_fingerprints=baseline_fingerprints,
                comparable=True,
            )
        )
    return _header(baseline_audit_id, previous.get("audit_id"), True, None, items)


def _compare_change(
    current: dict[str, Any],
    *,
    baseline_fingerprints: set[str] | None,
    baseline_audit_id: str | None,
    baseline_ruleset_hash: str | None,
) -> dict[str, Any]:
    """Label only findings this patch scan produced. Absence is not a fix."""
    if not baseline_audit_id or baseline_fingerprints is None:
        return _header(baseline_audit_id, None, False, "没有指定基线", [])
    if baseline_ruleset_hash and baseline_ruleset_hash != current.get("ruleset_hash"):
        return _header(baseline_audit_id, None, False, "规则集变化", [])
    known = baseline_fingerprints
    items = []
    for finding in _by_fingerprint(current.get("findings") or []).values():
        fingerprint_id = finding["fingerprint"]
        change = "persistent" if fingerprint_id in known else "new"
        items.append(
            _item(
                finding,
                change=change,
                reason=None,
                baseline_fingerprints=known,
                comparable=True,
            )
        )
    return _header(baseline_audit_id, None, True, None, items)


def _change(
    *,
    fingerprint_id: str,
    now: dict[str, Any] | None,
    before: dict[str, Any] | None,
    scan_ok: bool,
    enabled: set[str],
    scanned: set[str],
    excluded: set[str],
    previously_fixed: set[str],
) -> tuple[str | None, str | None]:
    if now and before:
        return "persistent", None
    if now and not before:
        if fingerprint_id in previously_fixed:
            return "recurrence", None
        return "new", None
    if before and not now:
        path = _norm(str(before.get("file") or ""))
        rule = str(before.get("canonical_rule") or before.get("rule_id") or "")
        if not scan_ok:
            return "unverified_gone", "scan_status"
        if rule not in enabled:
            return "unverified_gone", "rule_disabled"
        if path in excluded or path not in scanned:
            return "unverified_gone", "file_excluded"
        return "verified_fixed", None
    return None, None


def _item(
    finding: dict[str, Any],
    *,
    change: str | None,
    reason: str | None,
    baseline_fingerprints: set[str] | None,
    comparable: bool,
) -> dict[str, Any]:
    fingerprint_id = finding["fingerprint"]
    presence = None
    if comparable and baseline_fingerprints is not None:
        if fingerprint_id in baseline_fingerprints:
            presence = "present_in_baseline"
        elif change in {"new", "persistent", "recurrence"}:
            presence = "since_baseline"
    return {
        "fingerprint": fingerprint_id,
        "change": change,
        "baseline_presence": presence,
        "unverified_reason": reason,
        "rule_id": finding.get("rule_id"),
        "file": finding.get("file"),
        "severity": finding.get("severity"),
    }


def _by_fingerprint(findings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for finding in findings:
        fingerprint_id = finding["fingerprint"]
        current = grouped.get(fingerprint_id)
        if current is None or SEVERITY_RANK.get(finding.get("severity"), 9) < SEVERITY_RANK.get(
            current.get("severity"), 9
        ):
            grouped[fingerprint_id] = finding
    return grouped


def _header(
    baseline_audit_id: str | None,
    previous_audit_id: str | None,
    comparable: bool,
    reason: str | None,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    if not comparable:
        for item in items:
            item["baseline_presence"] = None
            item["change"] = None
    return {
        "baseline_audit_id": baseline_audit_id,
        "previous_audit_id": previous_audit_id,
        "comparable": comparable,
        "incomparable_reason": reason,
        "items": items,
    }


def _norm(path: str) -> str:
    return path.replace("\\", "/").strip()
