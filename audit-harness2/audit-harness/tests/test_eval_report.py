from eval.runner.reporting import render


def test_report_uses_counts_and_keeps_empty_rates_blank():
    text = render(
        {
            "suite": "review",
            "experiment_id": "review_current",
            "dataset_version": "review_v1",
            "smoke": False,
            "complete": True,
            "groups": {
                "baseline": {
                    "codeinj": {
                        "tp": 0,
                        "fn": 2,
                        "fp": 0,
                        "tn": 0,
                        "tpr": {"numerator": 0, "denominator": 2, "value": 0},
                        "fpr": {"numerator": 0, "denominator": 0, "value": None},
                    }
                }
            },
            "incomplete": [],
            "out_of_scope_findings": [],
        },
        "eval/results/example",
    )
    assert "0/2" in text
    assert "N/A" in text
    assert "0%" not in text
    assert "100%" not in text


def test_offline_report_does_not_need_a_new_scan(tmp_path):
    metrics = {
        "suite": "delivery",
        "experiment_id": "delivery_generated",
        "dataset_version": "delivery_v1",
        "smoke": False,
        "complete": False,
        "intercept_rate": {"numerator": 0, "denominator": 0, "value": None},
        "correct_pass_rate": {"numerator": 0, "denominator": 0, "value": None},
        "conditional_pass": [],
        "unsubmitted": ["async_docs_correct"],
        "details": [{"case_id": "session_api_correct", "result": "not_executed"}],
    }
    text = render(metrics, tmp_path)
    assert "N/A" in text
    assert "not_executed" in text
    assert "async_docs_correct" in text
