#!/usr/bin/env python3
"""Validate, run, score, and render Topic 1 evaluation experiments."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.runner.audit_exec import run_audit_cases
from eval.runner.common import (
    finish_manifest,
    load_dataset,
    load_experiment,
    prepare_run,
    read_json,
    resolve,
    select_cases,
    validate_experiment,
    write_json,
)
from eval.runner.reporting import write_report
from eval.runner.review_exec import run_review
from eval.runner.scoring import score_run


def validate_command(path: Path) -> int:
    problems = validate_experiment(path)
    if problems:
        for problem in problems:
            print(problem)
        return 1
    print(f"valid {path}")
    return 0


def run_command(path: Path) -> int:
    problems = validate_experiment(path)
    if problems:
        for problem in problems:
            print(problem)
        return 1
    experiment = load_experiment(path)
    dataset = load_dataset(experiment)
    cases = select_cases(experiment, dataset)
    run_dir = prepare_run(path, experiment)
    if experiment["suite"] == "review":
        write_json(run_dir / "labels.snapshot.json", read_json(resolve("eval/labels/review_v1.json")))
        run_review(run_dir, experiment, cases)
    elif experiment["suite"] == "delivery":
        mode = experiment["groups"][0]["mode"]
        run_audit_cases(run_dir, experiment, cases, mode=mode)
    elif experiment["suite"] == "recovery":
        run_audit_cases(run_dir, experiment, cases, mode="recovery")
    elif experiment["suite"] == "baseline":
        import asyncio

        from eval.runner.baseline_exec import run_baseline

        asyncio.run(run_baseline(run_dir, experiment, cases))
    else:
        print(f"unknown suite {experiment['suite']}")
        return 1
    finish_manifest(run_dir, "completed")
    score_run(run_dir)
    write_report(run_dir)
    print(run_dir)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("--experiment", required=True)
    run = sub.add_parser("run")
    run.add_argument("--experiment", required=True)
    score = sub.add_parser("score")
    score.add_argument("--run-dir", required=True)
    report = sub.add_parser("report")
    report.add_argument("--run-dir", required=True)
    args = parser.parse_args()
    if args.command == "validate":
        return validate_command(resolve(args.experiment))
    if args.command == "run":
        return run_command(resolve(args.experiment))
    run_dir = resolve(args.run_dir)
    if args.command == "score":
        score_run(run_dir)
        print(run_dir / "metrics.json")
        return 0
    write_report(run_dir)
    print(run_dir / "report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
