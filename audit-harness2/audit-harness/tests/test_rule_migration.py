import json
from pathlib import Path

from app.code_review.migration import disabled_ast_rules, load_migration
from app.code_review.scanner import CodeReviewScanner
from eval.runner.review_exec import run_review


def test_rules_without_coverage_stay_on_the_formal_scanner():
    table = load_migration()
    disabled = disabled_ast_rules(table)
    for item in table["rules"]:
        if item["decision"] != "migrated":
            assert item["ast_rule"] not in disabled
    kept = {item["ast_rule"] for item in table["rules"] if item["decision"] == "keep"}
    assert {"PY-REL-001", "PY-REL-002", "PY-MAINT-001"} <= kept


def test_only_a_migrated_decision_removes_a_rule(tmp_path: Path):
    table = {
        "rules": [
            {"ast_rule": "PY-SEC-002", "semgrep_rule": "audit.python.code-injection", "decision": "migrated"},
            {"ast_rule": "PY-REL-001", "semgrep_rule": None, "decision": "keep"},
        ]
    }
    assert disabled_ast_rules(table) == {"PY-SEC-002"}


def test_eval_can_still_run_the_pre_migration_scanner(tmp_path: Path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run_review(
        run_dir,
        {"groups": [{"name": "before", "mode": "ast_current"}]},
        [
            {
                "case_id": "dev_exec",
                "source": "custom",
                "label_scope": ["codeinj"],
                "expected_safe": False,
                "source_files": ["eval/sources/custom/d01.py"],
            }
        ],
    )
    row = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert any(item["rule_id"] == "PY-SEC-002" for item in row["findings"])
    scanner = CodeReviewScanner(disabled_rules={"PY-SEC-002"})
    findings = scanner.scan(
        Path(__file__).resolve().parents[1],
        [Path(__file__).resolve().parents[1] / "eval/sources/custom/d01.py"],
    )
    assert all(item.rule_id != "PY-SEC-002" for item in findings)
