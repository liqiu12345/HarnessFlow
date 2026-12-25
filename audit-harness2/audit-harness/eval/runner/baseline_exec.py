"""Real full scans and controlled comparisons for the baseline suite."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
import subprocess
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm.attributes import flag_modified

from app.baseline.compare import compare_scans
from app.code_review.fingerprint import stamp
from app.code_review.merge import merge_findings
from app.code_review.migration import disabled_ast_rules, semgrep_to_ast
from app.code_review.scanner import CodeReviewScanner
from app.code_review.semgrep_adapter import scan_files
from app.core.config import Settings
from app.db.base import Base
from app.models import (  # noqa: F401
    audit_artifact,
    audit_job,
    audit_step,
    finding_disposition,
    gate_policy,
    registered_project,
)
from app.models.audit_job import AuditJob
from app.quality.project_gate import evaluate_project_gate
from app.services.baseline_service import BaselineService, attach_ruleset
from app.services.project_service import ProjectService
from app.utils.id_generator import generate_id
from app.utils.time import utc_now
from eval.runner.common import append_raw, write_json


CLEAN = "def ok():\n    return 1\n"
BUG = "def run(request):\n    param = request.args.get('q')\n    return eval(param)\n"
BUG_MOVED = "\ndef run(request):\n    param = request.args.get('q')\n    return eval(param)\n"

VERSIONS = [
    ("v0_clean", CLEAN, None, "inconclusive"),
    ("v1_introduce", BUG, "new", "fail"),
    ("v2_still", BUG_MOVED, "persistent", "fail"),
    ("v3_fixed", CLEAN, "verified_fixed", "pass"),
    ("v4_recurrence", BUG, "recurrence", "fail"),
]


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
    )


def _review(repo: Path) -> dict[str, Any]:
    scanner = CodeReviewScanner(disabled_rules=disabled_ast_rules())
    files = scanner.collect_files(repo)
    semgrep = scan_files(repo, files)
    findings = merge_findings(scanner.scan(repo, files), semgrep["findings"], semgrep_to_ast())
    for finding in findings:
        stamp(finding)
    review = {
        "findings": [finding.model_dump(mode="json") for finding in findings],
        "scanned_files": [path.relative_to(repo).as_posix() for path in files],
        "semgrep": {"status": semgrep["status"], "engine": semgrep.get("engine")},
    }
    return attach_ruleset(review, scan_status=semgrep["status"])


async def run_baseline(run_dir: Path, experiment: dict[str, Any], cases: list[dict[str, Any]]) -> None:
    """Scan five commits, then record the controlled counterexamples."""
    del cases
    repo = run_dir / "project"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "audit@example.com")
    _git(repo, "config", "user.name", "Audit Eval")
    (repo / "app.py").write_text(CLEAN, encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")
    engine = create_async_engine(f"sqlite+aiosqlite:///{run_dir / 'baseline.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{run_dir / 'baseline.db'}",
        audit_repo_root=run_dir,
        workspace_root=run_dir / "workspaces",
    )
    introduced_fingerprint = None
    async with session_factory() as session:
        projects = ProjectService(session, settings)
        project = await projects.register(name="baseline-fixture", repo=str(repo))
        await projects.add_policy(project.project_id)
        policy = await projects.latest_policy(project.project_id)
        policy_payload = {
            "policy_id": policy.policy_id,
            "version": policy.version,
            **(policy.content or {}),
        }
        for index, (case_id, source, expected_change, expected_gate) in enumerate(VERSIONS):
            (repo / "app.py").write_text(source, encoding="utf-8")
            _git(repo, "add", "app.py")
            if _git(repo, "diff", "--cached", "--quiet", check=False).returncode != 0:
                _git(repo, "commit", "-m", case_id)
            review = _review(repo)
            moment = utc_now() + timedelta(seconds=index)
            job = AuditJob(
                id=generate_id(),
                requester_id="baseline-eval",
                project_id=project.project_id,
                repo=str(repo),
                audit_mode="full",
                api_document_hash="baseline",
                startup_command="python app.py",
                service_port=8000,
                profile="python-basic",
                sandbox_backend="docker",
                sandbox_image="eval",
                status="passed",
                summary={"code_review": review},
                risk_level="low",
                created_at=moment,
                updated_at=moment,
                completed_at=moment,
            )
            session.add(job)
            await session.commit()
            comparison = await BaselineService(session).compare(job, review)
            stored = json.loads(json.dumps({"code_review": {**review, "comparison": comparison}}))
            job.summary = stored
            flag_modified(job, "summary")
            await session.commit()
            if index == 0:
                await projects.set_baseline(project.project_id, job)
            fingerprints = [item.get("fingerprint") for item in review["findings"]]
            if case_id == "v1_introduce" and fingerprints:
                introduced_fingerprint = fingerprints[0]
            change = _single_change(comparison)
            gate = evaluate_project_gate(
                audit_id=job.id,
                policy=policy_payload,
                comparison=comparison,
                dispositions=[],
                api_results=[{"name": "health", "passed": True, "critical": True}],
                api_executed=True,
                scan_status=review["scan_status"],
                evidence_path=str(run_dir / "reviews" / f"{case_id}.json"),
            )
            (run_dir / "reviews").mkdir(exist_ok=True)
            write_json(run_dir / "reviews" / f"{case_id}.json", stored["code_review"])
            append_raw(
                run_dir,
                {
                    "case_id": case_id,
                    "group": "sequence",
                    "controlled": False,
                    "expected_change": expected_change,
                    "actual_change": change,
                    "check_change": True,
                    "comparable": comparison["comparable"],
                    "verified_fixed_count": _fix_count(comparison),
                    "fingerprint": fingerprints[0] if fingerprints else None,
                    "matches_introduced": fingerprints[0] == introduced_fingerprint if fingerprints and introduced_fingerprint else None,
                    "baseline_audit_id": comparison.get("baseline_audit_id"),
                    "ruleset_hash": review["ruleset"]["hash"],
                    "scan_status": review["scan_status"],
                    "gate": gate,
                    "expected_gate": expected_gate,
                    "check_gate": True,
                    "check_incomparable": False,
                    "check_false_fix": False,
                    "check_inconclusive": expected_gate == "inconclusive",
                },
            )
        baseline_id = project.baseline_audit_id
        project_id = project.project_id
        _controlled(run_dir, baseline_id, policy_payload)
    await engine.dispose()
    write_json(
        run_dir / "sequence.json",
        {
            "experiment_id": experiment["experiment_id"],
            "project_id": project_id,
            "baseline_audit_id": baseline_id,
            "introduced_fingerprint": introduced_fingerprint,
        },
    )


def _controlled(run_dir: Path, baseline_id: str | None, policy: dict[str, Any]) -> None:
    bug = {
        "fingerprint": "controlled-bug",
        "rule_id": "PY-SEC-002",
        "file": "app.py",
        "severity": "high",
        "canonical_rule": "PY-SEC-002",
    }
    previous = {
        "audit_id": "controlled-prev",
        "audit_mode": "full",
        "scan_status": "success",
        "ruleset_hash": "rules-v1",
        "enabled_rules": ["PY-SEC-002"],
        "scanned_files": ["app.py"],
        "excluded_files": [],
        "findings": [bug],
    }
    cases = [
        ("rule_disabled", {"enabled_rules": []}, "unverified_gone", False),
        ("file_excluded", {"excluded_files": ["app.py"]}, "unverified_gone", False),
        ("scan_failed", {"scan_status": "failed"}, "unverified_gone", False),
        ("ruleset_changed", {"ruleset_hash": "rules-v2"}, None, True),
    ]
    for case_id, updates, expected_change, incomparable in cases:
        current = {
            "audit_id": case_id,
            "audit_mode": "full",
            "scan_status": "success",
            "ruleset_hash": "rules-v1",
            "enabled_rules": ["PY-SEC-002"],
            "scanned_files": ["app.py"],
            "excluded_files": [],
            "findings": [],
        }
        current.update(updates)
        comparison = compare_scans(
            current=current,
            previous=previous,
            baseline_fingerprints={"controlled-bug"},
            previously_fixed=set(),
            baseline_audit_id=baseline_id,
        )
        append_raw(
            run_dir,
            {
                "case_id": case_id,
                "group": "controlled",
                "controlled": True,
                "expected_change": expected_change,
                "actual_change": _single_change(comparison),
                "check_change": expected_change is not None,
                "comparable": comparison["comparable"],
                "verified_fixed_count": _fix_count(comparison),
                "incomparable_reason": comparison.get("incomparable_reason"),
                "baseline_audit_id": baseline_id,
                "gate": None,
                "expected_gate": None,
                "check_gate": False,
                "check_incomparable": incomparable,
                "check_false_fix": expected_change == "unverified_gone",
                "check_inconclusive": False,
            },
        )
    missing_baseline = evaluate_project_gate(
        audit_id="no-baseline",
        policy=policy,
        comparison={"baseline_audit_id": None, "comparable": True, "items": []},
        dispositions=[],
        api_results=[{"name": "health", "passed": True, "critical": True}],
        api_executed=True,
        scan_status="success",
        evidence_path=str(run_dir / "sequence.json"),
    )
    failed_scan = evaluate_project_gate(
        audit_id="failed-scan",
        policy=policy,
        comparison={"baseline_audit_id": baseline_id, "comparable": True, "items": []},
        dispositions=[],
        api_results=[{"name": "health", "passed": True, "critical": True}],
        api_executed=True,
        scan_status="failed",
        evidence_path=str(run_dir / "sequence.json"),
    )
    for case_id, gate in (("no_baseline", missing_baseline), ("scan_not_success", failed_scan)):
        append_raw(
            run_dir,
            {
                "case_id": case_id,
                "group": "gate",
                "controlled": True,
                "expected_change": None,
                "actual_change": None,
                "check_change": False,
                "comparable": True,
                "verified_fixed_count": 0,
                "gate": gate,
                "expected_gate": "inconclusive",
                "check_gate": True,
                "check_incomparable": False,
                "check_false_fix": False,
                "check_inconclusive": True,
            },
        )


def _single_change(comparison: dict[str, Any] | None) -> str | None:
    items = (comparison or {}).get("items") or []
    if len(items) != 1:
        return None
    return items[0].get("change")


def _fix_count(comparison: dict[str, Any] | None) -> int:
    return sum(item.get("change") == "verified_fixed" for item in (comparison or {}).get("items") or [])
