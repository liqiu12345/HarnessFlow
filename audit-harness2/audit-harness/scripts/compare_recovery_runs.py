#!/usr/bin/env python3
"""Compare saved recovery experiments offline, preserving each run's eligibility rules."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.runner.scoring import score_recovery  # noqa: E402


def load(run):
    rows = [json.loads(line) for line in (run / "raw.jsonl").read_text().splitlines() if line]
    dataset = json.loads((run / "dataset.snapshot.json").read_text())
    saved = json.loads((run / "metrics.json").read_text())
    scored = score_recovery(rows)
    assert scored["recovery_rate"] == saved["recovery_rate"], (
        "saved score differs from recomputation"
    )
    return rows, dataset, scored


def compare(before, after, case_ids=None):
    old_rows, old_dataset, old_metrics = load(before)
    new_rows, new_dataset, new_metrics = load(after)
    assert old_dataset == new_dataset, "different datasets cannot form this fixed-scene comparison"
    all_cases = [item["case_id"] for item in old_dataset["cases"]]
    cases = case_ids or all_cases
    assert len(set(cases)) == len(cases) and set(cases) <= set(all_cases), "invalid case selection"
    if case_ids:
        old_rows = [r for r in old_rows if r["case_id"] in cases]
        new_rows = [r for r in new_rows if r["case_id"] in cases]
        old_metrics, new_metrics = score_recovery(old_rows), score_recovery(new_rows)
    groups = ["recovery_off", "recovery_on"]
    pairs = []
    for case in cases:
        for group in groups:
            old = [r for r in old_rows if r["case_id"] == case and r["group"] == group]
            new = [r for r in new_rows if r["case_id"] == case and r["group"] == group]
            assert len(old) == len(new) == 1, "each scene/group must have exactly one observation"
            pairs.append({"case_id": case, "group": group, "before": old[0], "after": new[0]})
    return {
        "before": str(before),
        "after": str(after),
        "dataset_identical": True,
        "before_metrics": old_metrics,
        "after_metrics": new_metrics,
        "shared_eligible_cases": sorted(
            set(old_metrics["denominator_cases"]) & set(new_metrics["denominator_cases"])
        ),
        "expected_cases": cases,
        "not_rerun_cases": [c for c in all_cases if c not in cases],
        "expected_groups": groups,
        "completed_before": sum(r["status"] == "completed" for r in old_rows),
        "completed_after": sum(r["status"] == "completed" for r in new_rows),
        "rows": pairs,
        "scope": "Historical Topic 1 checkpoint versus current Topic 8 checkpoint; intermediate "
        "platform changes prevent attribution to Worker changes alone.",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--case-ids", nargs="+")
    args = parser.parse_args()
    result = compare(args.before, args.after, args.case_ids)
    output = args.after / "comparison.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(output)


if __name__ == "__main__":
    main()
