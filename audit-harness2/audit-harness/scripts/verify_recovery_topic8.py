#!/usr/bin/env python3
"""Bounded recovery experiment: three fault types, three enabled repetitions."""

# ruff: noqa: E402
import argparse
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import docker
from app.core.config import Settings
from app.execution.context import instance_id
from eval.runner.audit_exec import IsolatedServer, _copy_report, _judge, _snapshot

SCENARIOS = ("slow_start", "readiness_503", "request_timeout")
CONTROLS = ("permanent_503", "permanent_timeout")
RUNTIME = {
    "DEFAULT_TIMEOUT_SECONDS": "45",
    "SERVICE_STARTUP_TIMEOUT_SECONDS": "1",
    "ACCEPTANCE_REQUEST_TIMEOUT_SECONDS": "0.3",
    "WORKER_CONCURRENCY": "1",
    "WORKER_TASK_TIMEOUT_SECONDS": "100",
    "DEPENDENCY_IMAGES_ENABLED": "true",
    "PYTHON_RUNTIME_IMAGES": "3.11=audit-harness/python-basic:3.11",
    "SANDBOX_ALLOWED_IMAGES": "audit-harness/python-basic:3.11",
    "COMPOSE_EXECUTOR_IMAGE": "audit-harness/python-basic:3.11",
}


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def hashes():
    paths = [*sorted((ROOT / "app").rglob("*.py")), Path(__file__).resolve()]
    paths += sorted((ROOT / "eval/fixtures/projects/recovery_extended").rglob("*"))
    return {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in paths
        if p.is_file() and "__pycache__" not in str(p)
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument("--controls", nargs="*", choices=CONTROLS, default=list(CONTROLS))
    parser.add_argument("--skip-off", action="store_true")
    args = parser.parse_args()
    scenarios, selected_controls = args.scenarios, args.controls
    run = (
        args.output
        or ROOT
        / "eval/results"
        / ("recovery_topic8_extended-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    ).resolve()
    run.mkdir(parents=True, exist_ok=False)
    save(
        run / "experiment.json",
        {
            "runtime": RUNTIME,
            "scenarios": scenarios,
            "controls": selected_controls,
            "enabled_repeats": 3,
            "off_repeats": 0 if args.skip_off else 1,
            "scope": "controlled temporary single-app GET suites; API recovery, not baseline gate",
        },
    )
    before = hashes()
    save(run / "source-hashes.json", before)
    print(run, flush=True)
    rows, servers = [], []
    started = time.monotonic()
    try:
        for group in ("recovery_on",) if args.skip_off else ("recovery_off", "recovery_on"):
            with IsolatedServer(run, group, RUNTIME) as server:
                servers.append(server)
                cases = (
                    [(s, 1) for s in scenarios]
                    if group == "recovery_off"
                    else [(s, repeat) for s in scenarios for repeat in range(1, 4)]
                    + [(s, 1) for s in selected_controls]
                )
                for scenario, repeat in cases:
                    trial = f"{scenario}_r{repeat}"
                    source = ROOT / "eval/fixtures/projects/recovery_extended" / scenario
                    snapshot = run / "snapshots" / group / trial
                    revision = _snapshot(source, snapshot, drop_suite=False)
                    began = time.monotonic()
                    audit_id, report = server.submit(
                        snapshot,
                        (source / "API.md").read_text(),
                        timeout_seconds=130,
                    )
                    _copy_report(run, trial, group, audit_id, report)
                    judged = _judge(report, [], [])
                    env = report.get("environment") or {}
                    recovery = report.get("recovery") or {}
                    row = {
                        "scenario": scenario,
                        "repeat": repeat,
                        "group": group,
                        "audit_id": audit_id,
                        "revision": revision,
                        "duration_ms": round((time.monotonic() - began) * 1000),
                        **judged,
                        "cleanup": env.get("cleanup"),
                        "facts": env.get("facts"),
                        "trusted_evidence": report.get("trusted_evidence"),
                        "recovery": recovery,
                        "status": report.get("status"),
                        "api_validation": report.get("api_validation"),
                    }
                    rows.append(row)
                    save(run / "raw.json", rows)
                    print(
                        group,
                        trial,
                        "passed=" + str(row["final_passed"]),
                        "retries=" + str(row["attempt_count"]),
                        "seconds=" + str(round(row["duration_ms"] / 1000, 1)),
                        flush=True,
                    )
        off = [r for r in rows if r["group"] == "recovery_off"]
        on = [r for r in rows if r["group"] == "recovery_on" and r["scenario"] in scenarios]
        controls = [r for r in rows if r["scenario"] in selected_controls]
        recovered = [
            r
            for r in on
            if r["initial_failed"]
            and r["attempt_count"] == 1
            and r["final_passed"]
            and not r["unrelated_block"]
            and r["trusted_evidence"]["state"] == "verified"
            and r["cleanup"]["status"] == "passed"
        ]
        checks = {
            "injection_controls_failed_without_retry": len(off) == len(scenarios)
            and all(not r["final_passed"] and r["attempt_count"] == 0 for r in off),
            "all_selected_recovered_with_one_retry": len(recovered)
            == len(on)
            == len(scenarios) * 3,
            "persistent_faults_stopped": len(controls) == len(selected_controls)
            and all(not r["final_passed"] and r["attempt_count"] == 1 for r in controls),
            "all_evidence_verified": all(
                r["trusted_evidence"]["state"] == "verified" for r in rows
            ),
            "all_task_cleanup_passed": all(r["cleanup"]["status"] == "passed" for r in rows),
            "source_unchanged_during_experiment": hashes() == before,
        }
        if args.skip_off:
            checks.pop("injection_controls_failed_without_retry")
        save(
            run / "metrics.json",
            {
                "checks": checks,
                "passed": all(checks.values()),
                "recovery": {
                    "numerator": len(recovered),
                    "denominator": len(on),
                    "rate": len(recovered) / len(on) if on else None,
                },
                "by_scenario": {
                    s: {
                        "recovered": sum(r["scenario"] == s for r in recovered),
                        "total": sum(r["scenario"] == s for r in on),
                    }
                    for s in scenarios
                },
                "duration_seconds": round(time.monotonic() - started, 3),
            },
        )
    finally:
        client = docker.from_env(timeout=10)
        remaining = {}
        try:
            for group in ("recovery_off", "recovery_on"):
                settings = Settings(
                    _env_file=None,
                    database_url=f"sqlite+aiosqlite:///{run / 'server' / group / 'audit.db'}",
                    workspace_root=run / "server" / group / "workspace",
                    local_access_root=run / "server" / group / "access",
                )
                filters = {"label": "audit-harness.instance=" + instance_id(settings)}
                remaining[group] = {
                    "containers": [c.id for c in client.containers.list(all=True, filters=filters)],
                    "networks": [n.id for n in client.networks.list(filters=filters)],
                    "volumes": [v.name for v in client.volumes.list(filters=filters)],
                }
        finally:
            client.close()
        cleanup = {
            "resources": remaining,
            "processes_stopped": all(
                s.process.poll() is not None and s.worker.poll() is not None for s in servers
            ),
        }
        cleanup["passed"] = cleanup["processes_stopped"] and all(
            not resources for group in remaining.values() for resources in group.values()
        )
        save(run / "cleanup.json", cleanup)
    metrics = json.loads((run / "metrics.json").read_text())
    print(json.dumps({"run": str(run), **metrics, "cleanup": cleanup["passed"]}), flush=True)
    return 0 if metrics["passed"] and cleanup["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
