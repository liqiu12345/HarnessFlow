from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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
from app.services.project_service import ProjectService
from app.utils.time import utc_now
from tests.test_project_registry import make_repo


def _policy() -> dict:
    return {"policy_id": "policy-1", "version": 1, "new_unwaived_high_max": 0, "critical_api_must_pass": True}


def _comparison(change: str, presence: str, *, baseline: str | None = "base", comparable: bool = True) -> dict:
    return {
        "baseline_audit_id": baseline,
        "previous_audit_id": "prev",
        "comparable": comparable,
        "incomparable_reason": None if comparable else "规则集变化",
        "items": [
            {
                "fingerprint": "bug",
                "change": change,
                "baseline_presence": presence,
                "severity": "high",
                "rule_id": "PY-SEC-002",
                "file": "app.py",
            }
        ],
    }


def _gate(**overrides):
    payload = {
        "audit_id": "audit-1",
        "policy": _policy(),
        "comparison": _comparison("new", "since_baseline"),
        "dispositions": [],
        "api_results": [{"name": "health", "passed": True, "critical": True}],
        "api_executed": True,
        "scan_status": "success",
        "evidence_path": "review.json",
    }
    payload.update(overrides)
    return evaluate_project_gate(**payload)


def test_new_high_fails_and_keeps_policy_evidence():
    result = _gate()
    assert result["status"] == "fail"
    assert result["policy_version"] == 1
    assert result["evidence"][0]["fingerprint"] == "bug"
    assert result["conditions"]


def test_active_waiver_passes_and_expired_waiver_fails():
    later = datetime.now(timezone.utc) + timedelta(days=1)
    earlier = datetime.now(timezone.utc) - timedelta(days=1)
    active = _gate(dispositions=[{"fingerprint": "bug", "status": "false_positive", "reason": "测试替身", "expires_at": later}])
    expired = _gate(dispositions=[{"fingerprint": "bug", "status": "risk_accepted", "reason": "临时接受", "expires_at": earlier}])
    assert active["status"] == "pass"
    assert expired["status"] == "fail"


def test_baseline_high_does_not_fail_but_a_persistent_new_high_does():
    historical = _gate(comparison=_comparison("persistent", "present_in_baseline"))
    carried = _gate(comparison=_comparison("persistent", "since_baseline"))
    assert historical["status"] == "pass"
    assert carried["status"] == "fail"


def test_missing_baseline_scan_or_api_is_inconclusive_and_not_pass():
    assert _gate(comparison=_comparison("new", "since_baseline", baseline=None))["status"] == "inconclusive"
    assert _gate(scan_status="failed")["status"] == "inconclusive"
    assert _gate(api_executed=False)["status"] == "inconclusive"
    assert _gate(comparison=_comparison("new", "since_baseline", comparable=False))["status"] == "inconclusive"


@pytest.mark.asyncio
async def test_saved_waiver_expires(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    repo = root / "repo"
    make_repo(repo)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}", audit_repo_root=root)
    async with session_factory() as session:
        projects = ProjectService(session, settings)
        project = await projects.register(name="demo", repo=str(repo))
        await projects.upsert_disposition(
            project_id=project.project_id,
            fingerprint="bug",
            status="false_positive",
            actor="reviewer",
            reason="不是外部输入",
            expires_at=utc_now() - timedelta(seconds=1),
        )
        rows = await projects.list_dispositions(project.project_id)
        job = AuditJob(
            id="audit-1",
            requester_id="eval",
            project_id=project.project_id,
            repo=str(repo),
            audit_mode="full",
            api_document_hash="hash",
            startup_command="python app.py",
            service_port=8000,
            profile="python-basic",
            sandbox_backend="docker",
            sandbox_image="local",
            status="passed",
            summary={"code_review": {"scan_status": "success"}},
            risk_level="low",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        session.add(job)
        await session.commit()
        pinned = await projects.set_baseline(project.project_id, job)
        policy = await projects.add_policy(project.project_id)
    assert pinned.baseline_audit_id == "audit-1"
    assert policy.version == 1
    result = _gate(dispositions=[{
        "fingerprint": rows[0].fingerprint,
        "status": rows[0].status,
        "reason": rows[0].reason,
        "expires_at": rows[0].expires_at,
    }])
    assert result["status"] == "fail"
    await engine.dispose()


def test_current_judgment_passes_a_complete_first_audit_without_a_baseline():
    policy = {**_policy(), "judgment": "current_checks"}
    result = _gate(
        policy=policy,
        comparison={"baseline_audit_id": None, "comparable": False, "items": []},
    )
    assert result["status"] == "pass"
    assert result["history"]["status"] == "not_performed"


def test_current_judgment_still_fails_an_unwaived_high_without_a_baseline():
    policy = {**_policy(), "judgment": "current_checks"}
    result = _gate(
        policy=policy,
        comparison={"baseline_audit_id": None, "comparable": False, "items": [
            {"fingerprint": "bug", "severity": "high", "change": "uncompared"}
        ]},
    )
    assert result["status"] == "fail"
    assert "未放行的阻断级问题为零" in result["blocking_reasons"]
