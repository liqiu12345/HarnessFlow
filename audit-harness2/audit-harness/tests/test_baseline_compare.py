from app.baseline.compare import compare_scans


def _finding(fingerprint: str, *, rule: str = "PY-SEC-002", file: str = "app.py") -> dict:
    return {
        "fingerprint": fingerprint,
        "rule_id": rule,
        "file": file,
        "severity": "high",
        "canonical_rule": rule,
    }


def _scan(audit_id: str, findings: list[dict], **overrides) -> dict:
    payload = {
        "audit_id": audit_id,
        "audit_mode": "full",
        "scan_status": "success",
        "ruleset_hash": "rules-v1",
        "enabled_rules": ["PY-SEC-002"],
        "scanned_files": ["app.py"],
        "excluded_files": [],
        "findings": findings,
    }
    payload.update(overrides)
    return payload


def test_sequence_marks_new_persistent_fixed_and_recurrence():
    bug = _finding("bug")
    introduced = compare_scans(
        current=_scan("a2", [bug]),
        previous=_scan("a1", []),
        baseline_fingerprints=set(),
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    still = compare_scans(
        current=_scan("a3", [_finding("bug")]),
        previous=_scan("a2", [bug]),
        baseline_fingerprints=set(),
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    fixed = compare_scans(
        current=_scan("a4", []),
        previous=_scan("a3", [bug]),
        baseline_fingerprints=set(),
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    recurred = compare_scans(
        current=_scan("a5", [bug]),
        previous=_scan("a4", []),
        baseline_fingerprints=set(),
        previously_fixed={"bug"},
        baseline_audit_id="a1",
    )
    assert introduced["items"][0]["change"] == "new"
    assert introduced["items"][0]["baseline_presence"] == "since_baseline"
    assert still["items"][0]["change"] == "persistent"
    assert fixed["items"][0]["change"] == "verified_fixed"
    assert recurred["items"][0]["change"] == "recurrence"


def test_first_scan_is_not_labeled_new():
    result = compare_scans(
        current=_scan("a1", [_finding("bug")]),
        previous=None,
        baseline_fingerprints=None,
        previously_fixed=set(),
        baseline_audit_id=None,
    )
    assert result["items"][0]["change"] is None
    assert result["items"][0]["baseline_presence"] is None


def test_disappearance_without_a_complete_scan_is_not_a_fix():
    bug = _finding("bug")
    previous = _scan("a1", [bug])
    closed_rule = compare_scans(
        current=_scan("a2", [], enabled_rules=[]),
        previous=previous,
        baseline_fingerprints={"bug"},
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    excluded = compare_scans(
        current=_scan("a3", [], excluded_files=["app.py"]),
        previous=previous,
        baseline_fingerprints={"bug"},
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    failed = compare_scans(
        current=_scan("a4", [], scan_status="failed"),
        previous=previous,
        baseline_fingerprints={"bug"},
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    assert [item["change"] for item in closed_rule["items"]] == ["unverified_gone"]
    assert closed_rule["items"][0]["unverified_reason"] == "rule_disabled"
    assert excluded["items"][0]["unverified_reason"] == "file_excluded"
    assert failed["items"][0]["unverified_reason"] == "scan_status"
    assert "verified_fixed" not in {item["change"] for item in closed_rule["items"] + excluded["items"] + failed["items"]}


def test_ruleset_change_is_incomparable_and_has_no_fix_count():
    result = compare_scans(
        current=_scan("a2", [], ruleset_hash="rules-v2"),
        previous=_scan("a1", [_finding("bug")]),
        baseline_fingerprints={"bug"},
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    assert result["comparable"] is False
    assert result["incomparable_reason"] == "规则集变化"
    assert result["items"] == []


def test_line_move_stays_on_the_same_fingerprint():
    result = compare_scans(
        current=_scan("a2", [_finding("same")]),
        previous=_scan("a1", [_finding("same")]),
        baseline_fingerprints=set(),
        previously_fixed=set(),
        baseline_audit_id="a1",
    )
    assert result["items"][0]["change"] == "persistent"
    assert result["items"][0]["fingerprint"] == "same"


def test_change_scan_labels_only_findings_in_the_patch():
    current = _scan(
        "change-1",
        [_finding("known"), _finding("fresh")],
        audit_mode="change",
    )
    result = compare_scans(
        current=current,
        previous=_scan("full-1", [_finding("known"), _finding("outside")]),
        baseline_fingerprints={"known", "outside"},
        previously_fixed=set(),
        baseline_audit_id="base",
        baseline_ruleset_hash="rules-v1",
    )
    by_id = {item["fingerprint"]: item for item in result["items"]}
    assert result["comparable"] is True
    assert set(by_id) == {"known", "fresh"}
    assert by_id["known"]["baseline_presence"] == "present_in_baseline"
    assert by_id["fresh"]["baseline_presence"] == "since_baseline"
    assert by_id["fresh"]["change"] == "new"


def test_change_scan_without_baseline_is_not_comparable():
    result = compare_scans(
        current=_scan("change-1", [_finding("fresh")], audit_mode="change"),
        previous=None,
        baseline_fingerprints=None,
        previously_fixed=set(),
        baseline_audit_id=None,
    )
    assert result["comparable"] is False
    assert result["items"] == []
    assert result["incomparable_reason"] == "没有指定基线"
