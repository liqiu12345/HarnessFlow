"""Score saved evaluation evidence without calling the audit service again."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from eval.runner.common import RECOVERABLE, read_json, read_raw, write_json


def _rule_matches(item: dict[str, Any], expected: set[str]) -> bool:
    return item.get("rule_id") in expected or item.get("corresponds_to") in expected


def ratio(numerator: int, denominator: int) -> dict[str, Any]:
    if denominator == 0:
        return {"numerator": numerator, "denominator": 0, "value": None}
    return {
        "numerator": numerator,
        "denominator": denominator,
        "value": numerator / denominator,
    }


def score_review(rows: list[dict[str, Any]], labels: dict[str, dict[str, Any]]) -> dict[str, Any]:
    tables: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"tp": 0, "fn": 0, "fp": 0, "tn": 0}
    )
    adjudications = []
    incomplete = []
    out_of_scope = []
    for row in rows:
        label = labels[row["case_id"]]
        category = label["category"]
        if row.get("source") == "custom":
            category = f"custom:{category}"
        key = (row["group"], category)
        if row["status"] != "completed":
            incomplete.append({"case_id": row["case_id"], "group": row["group"], "status": row["status"]})
            adjudications.append(
                {
                    "case_id": row["case_id"],
                    "group": row["group"],
                    "decision": row["status"],
                    "reason": row.get("reason") or row.get("error") or row["status"],
                    "evidence": "raw.jsonl",
                }
            )
            continue
        expected = set(label["expected_rules"])
        matched = [item for item in row["findings"] if _rule_matches(item, expected)]
        extra = [item for item in row["findings"] if not _rule_matches(item, expected)]
        for item in extra:
            out_of_scope.append({"case_id": row["case_id"], "rule_id": item["rule_id"], "line": item["line"]})
        if label["expected_safe"]:
            decision = "fp" if matched else "tn"
        else:
            decision = "tp" if matched else "fn"
        tables[key][decision] += 1
        adjudications.append(
            {
                "case_id": row["case_id"],
                "group": row["group"],
                "decision": decision,
                "reason": "对应规则命中" if matched else "标注范围内没有对应规则",
                "evidence": [item["rule_id"] for item in matched] or "raw.jsonl",
            }
        )
    categories = {}
    for (group, category), counts in sorted(tables.items()):
        categories.setdefault(group, {})[category] = {
            **counts,
            "tpr": ratio(counts["tp"], counts["tp"] + counts["fn"]),
            "fpr": ratio(counts["fp"], counts["fp"] + counts["tn"]),
        }
    return {
        "suite": "review",
        "complete": not incomplete,
        "groups": categories,
        "incomplete": incomplete,
        "out_of_scope_findings": out_of_scope,
        "adjudications": adjudications,
    }


def score_delivery(rows: list[dict[str, Any]]) -> dict[str, Any]:
    intercept_hit = 0
    intercept_total = 0
    correct_hit = 0
    correct_total = 0
    details = []
    unsubmitted = []
    incomplete = []
    conditional = []
    for row in rows:
        if row["status"] == "unsubmitted":
            unsubmitted.append(row["case_id"])
            continue
        if row["status"] == "not_executed":
            incomplete.append(row)
            details.append({"case_id": row["case_id"], "result": "not_executed"})
            continue
        if row["status"] != "completed":
            incomplete.append(row)
            if row.get("oracle") == "expressible" and row.get("role") == "defect":
                intercept_total += 1
            if row.get("oracle") == "expressible" and row.get("role") == "correct":
                correct_total += 1
            details.append({"case_id": row["case_id"], "result": row["status"]})
            continue
        if row.get("role") == "pre_baseline":
            details.append({"case_id": row["case_id"], "result": "pre_baseline", "gate": row.get("gate_status")})
            continue
        if row["role"] == "correct":
            correct_total += 1
            assertions_ok = not row.get("assertion_failures")
            if row["gate_status"] == "pass" and assertions_ok:
                correct_hit += 1
                result = "pass"
            elif row["gate_status"] == "conditional_pass" and assertions_ok:
                conditional.append(row["case_id"])
                result = "conditional_pass"
            elif row["gate_status"] == "fail":
                result = "false_block"
            else:
                result = "assertions_failed"
            details.append({"case_id": row["case_id"], "result": result, "gate": row["gate_status"]})
        else:
            intercept_total += 1
            caught = bool(row["preset_failures"]) and row["preset_executed"]
            blocked = row["gate_status"] == "fail" and not row["unrelated_block"]
            if row["gate_status"] == "conditional_pass":
                conditional.append(row["case_id"])
            intercept = caught and blocked
            intercept_hit += int(intercept)
            details.append(
                {
                    "case_id": row["case_id"],
                    "result": "intercept" if intercept else "not_intercept",
                    "gate": row["gate_status"],
                    "preset_failures": row["preset_failures"],
                    "unrelated_block": row["unrelated_block"],
                }
            )
    return {
        "suite": "delivery",
        "complete": not incomplete,
        "mode": rows[0]["group"] if rows else None,
        "intercept_rate": ratio(intercept_hit, intercept_total),
        "correct_pass_rate": ratio(correct_hit, correct_total),
        "conditional_pass": conditional,
        "unsubmitted": unsubmitted,
        "details": details,
        "incomplete": [{"case_id": row["case_id"], "status": row["status"]} for row in incomplete],
    }


def score_recovery(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_case: dict[str, dict[str, Any]] = defaultdict(dict)
    for row in rows:
        by_case[row["case_id"]][row["group"]] = row
    denominator = []
    invalid = []
    controls = []
    success = 0
    for case_id, groups in by_case.items():
        sample = next(iter(groups.values()))
        category = None
        for row in groups.values():
            if row.get("actual_category"):
                category = row["actual_category"]
                break
        if sample.get("kind") == "permanent_control":
            controls.append(
                {
                    "case_id": case_id,
                    "category": category,
                    "groups": {
                        name: {
                            "final_passed": row.get("final_passed"),
                            "attempts": row.get("attempt_count"),
                            "gate": row.get("gate_status"),
                        }
                        for name, row in groups.items()
                    },
                }
            )
            continue
        if category not in RECOVERABLE or any(row["status"] != "completed" for row in groups.values()):
            invalid.append({"case_id": case_id, "category": category, "statuses": {name: row["status"] for name, row in groups.items()}})
            continue
        denominator.append(case_id)
        enabled = groups.get("recovery_on", {})
        recovered = (
            enabled.get("status") == "completed"
            and enabled.get("initial_failed")
            and enabled.get("attempt_count", 0) > 0
            and enabled.get("final_passed")
            and not enabled.get("unrelated_block")
        )
        success += int(bool(recovered))
    return {
        "suite": "recovery",
        "complete": not invalid,
        "recovery_rate": ratio(success, len(denominator)),
        "denominator_cases": denominator,
        "invalid_injections": invalid,
        "permanent_controls": controls,
        "groups": {
            case_id: {
                name: {
                    "category": row.get("actual_category"),
                    "attempts": row.get("attempt_count"),
                    "final_passed": row.get("final_passed"),
                    "gate": row.get("gate_status"),
                }
                for name, row in groups.items()
            }
            for case_id, groups in by_case.items()
        },
    }


def score_baseline(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Score change labels, false fixes, comparability, and gate explanations."""
    change_rows = [row for row in rows if row.get("check_change")]
    change_hits = sum(row.get("actual_change") == row.get("expected_change") for row in change_rows)
    false_rows = [row for row in rows if row.get("check_false_fix")]
    false_fixes = sum(row.get("actual_change") == "verified_fixed" for row in false_rows)
    comparable_rows = [row for row in rows if row.get("check_incomparable")]
    comparable_hits = sum(
        row.get("comparable") is False and row.get("verified_fixed_count") == 0
        for row in comparable_rows
    )
    gate_rows = [row for row in rows if row.get("check_gate")]
    gate_hits = sum(_gate_explained(row.get("gate")) for row in gate_rows)
    inconclusive_rows = [row for row in rows if row.get("check_inconclusive")]
    inconclusive_hits = sum(
        (row.get("gate") or {}).get("status") == "inconclusive"
        for row in inconclusive_rows
    )
    return {
        "suite": "baseline",
        "complete": bool(rows) and change_hits == len(change_rows) and false_fixes == 0,
        "change_accuracy": ratio(change_hits, len(change_rows)),
        "false_fixes": ratio(false_fixes, len(false_rows)),
        "incomparable_exposed": ratio(comparable_hits, len(comparable_rows)),
        "gate_explained": ratio(gate_hits, len(gate_rows)),
        "inconclusive": ratio(inconclusive_hits, len(inconclusive_rows)),
        "rows": [
            {
                "case_id": row.get("case_id"),
                "expected_change": row.get("expected_change"),
                "actual_change": row.get("actual_change"),
                "gate": (row.get("gate") or {}).get("status"),
            }
            for row in rows
        ],
    }


def _gate_explained(gate: dict[str, Any] | None) -> bool:
    if not gate:
        return False
    return gate.get("policy_version") is not None and bool(gate.get("conditions")) and bool(gate.get("evidence"))


def score_run(run_dir) -> dict[str, Any]:
    experiment = read_json(run_dir / "experiment.snapshot.json")
    rows = read_raw(run_dir)
    if experiment["suite"] == "review":
        label_path = run_dir / "labels.snapshot.json"
        payload = read_json(label_path)
        labels = {item["case_id"]: item for item in payload["labels"]}
        metrics = score_review(rows, labels)
    elif experiment["suite"] == "delivery":
        metrics = score_delivery(rows)
    elif experiment["suite"] == "recovery":
        metrics = score_recovery(rows)
    elif experiment["suite"] == "baseline":
        metrics = score_baseline(rows)
    else:
        raise ValueError(f"unknown suite {experiment['suite']}")
    metrics["dataset_version"] = read_json(run_dir / "dataset.snapshot.json").get("dataset_version")
    metrics["experiment_id"] = experiment["experiment_id"]
    metrics["smoke"] = bool(experiment.get("smoke"))
    timing_path = run_dir / "scan_timing.json"
    if timing_path.exists():
        metrics["scan_timing"] = read_json(timing_path)
    write_json(run_dir / "metrics.json", {key: value for key, value in metrics.items() if key != "adjudications"})
    if "adjudications" in metrics:
        write_json(run_dir / "adjudications.json", metrics["adjudications"])
    return metrics
