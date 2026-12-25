import json

from eval.runner.audit_exec import _judge
from eval.runner.scoring import ratio, score_delivery, score_recovery, score_review


def test_review_rates_do_not_mix_custom_or_unmapped_rules():
    rows = [
        {
            "case_id": "bad",
            "group": "baseline",
            "status": "completed",
            "source": "owasp_python",
            "expected_safe": False,
            "findings": [{"rule_id": "PY-SEC-002", "line": 1}, {"rule_id": "PY-MAINT-001", "line": 2}],
        },
        {
            "case_id": "safe",
            "group": "baseline",
            "status": "completed",
            "source": "owasp_python",
            "expected_safe": True,
            "findings": [{"rule_id": "PY-MAINT-001", "line": 3}],
        },
        {
            "case_id": "custom_bad",
            "group": "baseline",
            "status": "completed",
            "source": "custom",
            "expected_safe": False,
            "findings": [],
        },
        {
            "case_id": "broken",
            "group": "baseline",
            "status": "error",
            "source": "owasp_python",
            "error": "missing",
        },
    ]
    labels = {
        "bad": {"category": "codeinj", "expected_safe": False, "expected_rules": ["PY-SEC-002"]},
        "safe": {"category": "codeinj", "expected_safe": True, "expected_rules": ["PY-SEC-002"]},
        "custom_bad": {"category": "hardcoded_secret", "expected_safe": False, "expected_rules": ["PY-SEC-001"]},
        "broken": {"category": "codeinj", "expected_safe": True, "expected_rules": ["PY-SEC-002"]},
    }
    metrics = score_review(rows, labels)
    codeinj = metrics["groups"]["baseline"]["codeinj"]
    assert codeinj["tp"] == 1
    assert codeinj["tn"] == 1
    assert codeinj["fp"] == 0
    assert metrics["groups"]["baseline"]["custom:hardcoded_secret"]["fn"] == 1
    assert metrics["out_of_scope_findings"]
    assert metrics["incomplete"][0]["case_id"] == "broken"
    assert ratio(0, 0)["value"] is None


def test_llm_review_ids_do_not_count_before_adjudication():
    rows = [
        {
            "case_id": "owasp_BenchmarkTest00074",
            "group": "llm",
            "status": "needs_review",
            "source": "owasp_python",
            "expected_safe": False,
            "reason": "模型发现待复核，不自动计入检出率或误报率",
            "findings": [{"rule_id": "LLM-REVIEW-001", "line": 51}, {"rule_id": "PY-SEC-002", "line": 51}],
        }
    ]
    labels = {
        "owasp_BenchmarkTest00074": {
            "category": "codeinj",
            "expected_safe": False,
            "expected_rules": ["PY-SEC-002"],
        }
    }
    metrics = score_review(rows, labels)
    assert "llm" not in metrics["groups"]
    assert metrics["incomplete"][0]["status"] == "needs_review"


def test_single_assertion_failure_is_not_an_intercept_when_gate_passes_conditionally():
    rows = [
        {
            "case_id": "session_api_update_ignored",
            "group": "fixed_suite",
            "status": "completed",
            "role": "defect",
            "oracle": "expressible",
            "gate_status": "conditional_pass",
            "preset_failures": ["read_updated"],
            "preset_executed": True,
            "unrelated_block": False,
        }
    ]
    metrics = score_delivery(rows)
    assert metrics["intercept_rate"] == {"numerator": 0, "denominator": 1, "value": 0.0}
    assert metrics["conditional_pass"] == ["session_api_update_ignored"]


def test_unrelated_high_finding_does_not_count_as_detection():
    rows = [
        {
            "case_id": "session_api_delete_still_visible",
            "group": "fixed_suite",
            "status": "completed",
            "role": "defect",
            "oracle": "expressible",
            "gate_status": "fail",
            "preset_failures": [],
            "preset_executed": True,
            "unrelated_block": True,
        }
    ]
    metrics = score_delivery(rows)
    assert metrics["details"][0]["result"] == "not_intercept"


def test_recovery_success_requires_a_confirmed_category_and_real_retry():
    rows = [
        {
            "case_id": "slow_start",
            "group": "recovery_off",
            "kind": "candidate",
            "status": "completed",
            "actual_category": "SERVICE_READY_ERROR",
            "attempt_count": 0,
            "initial_failed": True,
            "final_passed": False,
            "unrelated_block": False,
        },
        {
            "case_id": "slow_start",
            "group": "recovery_on",
            "kind": "candidate",
            "status": "completed",
            "actual_category": "SERVICE_READY_ERROR",
            "attempt_count": 1,
            "initial_failed": True,
            "final_passed": True,
            "unrelated_block": False,
        },
        {
            "case_id": "permanent_exit",
            "group": "recovery_on",
            "kind": "permanent_control",
            "status": "completed",
            "actual_category": "PROJECT_CODE_ERROR",
            "attempt_count": 0,
            "final_passed": False,
            "gate_status": "fail",
        },
        {
            "case_id": "missed_category",
            "group": "recovery_on",
            "kind": "candidate",
            "status": "completed",
            "actual_category": "PROJECT_CODE_ERROR",
            "attempt_count": 0,
            "initial_failed": True,
            "final_passed": False,
            "unrelated_block": False,
        },
    ]
    metrics = score_recovery(rows)
    assert metrics["denominator_cases"] == ["slow_start"]
    assert metrics["recovery_rate"]["numerator"] == 1
    assert metrics["invalid_injections"][0]["case_id"] == "missed_category"
    assert metrics["permanent_controls"][0]["case_id"] == "permanent_exit"


def test_generated_preset_matches_the_check_not_the_display_name(tmp_path):
    suite = tmp_path / "acceptance_suite.json"
    suite.write_text(
        json.dumps(
            {
                "tests": [
                    {
                        "id": "gen-1",
                        "name": "创建会话 - read after",
                        "method": "GET",
                        "path": "/sessions/{{abc.id}}",
                        "expected_status": 200,
                        "assertions": [
                            {"path": "title", "operator": "equals", "expected": "alpha"}
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = tmp_path / "acceptance_result.json"
    result.write_text(
        json.dumps(
            {
                "tests": [
                    {
                        "test_id": "gen-1",
                        "name": "创建会话 - read after",
                        "passed": False,
                        "failures": ["expected status 200, got 404"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    report = {
        "quality": {
            "gate": {"status": "fail", "blocking_reasons": ["关键接口未全部通过"]},
            "metrics": {"service_started": True, "dependency_ready": True},
        },
        "artifacts": {
            "acceptance_suite_json": str(suite),
            "acceptance_result_json": str(result),
        },
        "steps": [],
    }
    judged = _judge(
        report,
        ["read_created"],
        [
            {
                "id": "read_created",
                "name": "read created",
                "method": "GET",
                "path": "/sessions/{{id}}",
                "expected_status": 200,
                "assertions": [
                    {"path": "title", "operator": "equals", "expected": "alpha"}
                ],
            }
        ],
    )
    assert judged["preset_executed"] is True
    assert judged["preset_failures"] == ["read_created"]
