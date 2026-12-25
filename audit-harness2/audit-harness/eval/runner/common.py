"""Shared loading, validation, and run-directory helpers."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RECOVERABLE = {
    "DB_READY_ERROR",
    "SERVICE_READY_ERROR",
    "TEMP_ENV_ERROR",
    "API_TIMEOUT_ERROR",
}


class EvalError(Exception):
    """Invalid evaluation input."""


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve(path_text: str) -> Path:
    path = Path(path_text)
    return path if path.is_absolute() else ROOT / path


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_experiment(path: Path) -> dict[str, Any]:
    experiment = read_json(path)
    required = ["experiment_id", "suite", "dataset", "split", "groups", "repeats", "concurrency"]
    missing = [key for key in required if key not in experiment]
    if missing:
        raise EvalError(f"experiment missing {', '.join(missing)}")
    if experiment["concurrency"] != 1 and experiment["suite"] != "review":
        raise EvalError("delivery and recovery experiments must use concurrency 1")
    if experiment["suite"] == "recovery":
        modes = [group["mode"] for group in experiment["groups"]]
        if "recovery_off" in modes and "recovery_on" not in modes:
            raise EvalError("recovery comparison needs both off and on groups")
    return experiment


def load_dataset(experiment: dict[str, Any]) -> dict[str, Any]:
    return read_json(resolve(experiment["dataset"]))


def select_cases(experiment: dict[str, Any], dataset: dict[str, Any]) -> list[dict[str, Any]]:
    wanted = set(experiment.get("case_ids") or [])
    selected = []
    for case in dataset["cases"]:
        if case["split"] != experiment["split"]:
            continue
        if wanted and case["case_id"] not in wanted:
            continue
        selected.append(case)
    if wanted and {case["case_id"] for case in selected} != wanted:
        raise EvalError("smoke case_ids do not match the dataset split")
    if not selected:
        raise EvalError("experiment selected no cases")
    return selected


def validate_experiment(experiment_path: Path) -> list[str]:
    """Return human-readable problems. An empty list means the input can run."""
    problems: list[str] = []
    try:
        experiment = load_experiment(experiment_path)
        dataset = load_dataset(experiment)
        cases = select_cases(experiment, dataset)
    except (OSError, json.JSONDecodeError, KeyError, EvalError) as exc:
        return [str(exc)]
    families: dict[str, set[str]] = {}
    seen: set[str] = set()
    for case in dataset["cases"]:
        if case["case_id"] in seen:
            problems.append(f"duplicate case_id {case['case_id']}")
        seen.add(case["case_id"])
        families.setdefault(case["family_id"], set()).add(case["split"])
        for relative in case.get("source_files") or [case.get("source_dir", "")]:
            if relative and not resolve(relative).exists():
                problems.append(f"missing source {relative}")
        patch = case.get("patch")
        if patch and not resolve(patch).exists():
            problems.append(f"missing patch {patch}")
    for family, splits in families.items():
        if len(splits) > 1:
            problems.append(f"family {family} crosses splits")
    if dataset["suite"] == "review":
        labels = read_json(ROOT / "eval" / "labels" / "review_v1.json")
        label_ids = {item["case_id"] for item in labels["labels"]}
        for case in cases:
            if case["case_id"] not in label_ids:
                problems.append(f"missing label {case['case_id']}")
            if case["measurement_group"] != "in_scope":
                problems.append(f"{case['case_id']} is outside the frozen scope")
        lock = read_json(ROOT / "eval" / "sources" / "owasp_python.lock.json")
        if lock["commit"] != "f1291485808b66e20ddb6b01b10dc71b3df8c8ba":
            problems.append("benchmark commit changed")
    if dataset["suite"] == "delivery":
        submitted = [case for case in dataset["cases"] if case["submit_to_audit"]]
        if [case["case_id"] for case in submitted] != [
            "session_api_correct",
            "session_api_save_not_persisted",
            "session_api_update_ignored",
            "session_api_delete_still_visible",
        ]:
            problems.append("only the four session versions may be submitted")
        for case in dataset["cases"]:
            if not case["submit_to_audit"] and case["oracle"] != "oracle_not_expressible":
                problems.append(f"{case['case_id']} must stay unsubmitted")
    if experiment["suite"] == "recovery":
        for group in experiment["groups"]:
            if group["mode"] == "recovery_off" and experiment.get("memory", {}).get("project") != "empty":
                problems.append("recovery_off must start from empty memory")
    return problems


def git_snapshot() -> dict[str, str]:
    def run(*args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    return {
        "commit": run("rev-parse", "HEAD"),
        "dirty": "true" if run("status", "--porcelain") else "false",
        "python": platform.python_version(),
        "platform": platform.platform(),
    }


def prepare_run(experiment_path: Path, experiment: dict[str, Any]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = ROOT / "eval" / "results" / f"{experiment['experiment_id']}-{stamp}"
    run_dir.mkdir(parents=True)
    (run_dir / "artifacts").mkdir()
    write_json(run_dir / "experiment.snapshot.json", experiment)
    dataset = load_dataset(experiment)
    write_json(run_dir / "dataset.snapshot.json", dataset)
    write_json(run_dir / "environment.json", git_snapshot())
    write_json(
        run_dir / "manifest.json",
        {
            "run_id": run_dir.name,
            "experiment_id": experiment["experiment_id"],
            "smoke": bool(experiment.get("smoke")),
            "case_ids": [case["case_id"] for case in select_cases(experiment, dataset)],
            "stage": "running",
            "started_at": now(),
            "ended_at": None,
            "experiment_path": str(experiment_path),
        },
    )
    return run_dir


def finish_manifest(run_dir: Path, stage: str) -> None:
    manifest = read_json(run_dir / "manifest.json")
    manifest["stage"] = stage
    manifest["ended_at"] = now()
    write_json(run_dir / "manifest.json", manifest)


def append_raw(run_dir: Path, row: dict[str, Any]) -> None:
    with (run_dir / "raw.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_raw(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "raw.jsonl"
    if not path.exists():
        raise EvalError("raw.jsonl is missing")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
