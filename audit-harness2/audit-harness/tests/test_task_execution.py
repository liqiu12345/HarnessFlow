"""Focused Topic 8 database checks; container scenarios live in the bounded acceptance script."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.db.base import Base
from app.execution.context import OwnershipLost
from app.execution.queue import TaskQueue
from app.memory.recovery_memory import RecoveryAdvisor, RecoveryMemoryStore
from app.models.audit_artifact import AuditArtifact
from app.models.audit_job import AuditJob
from app.models.audit_step import AuditStep
from app.models.recovery_outcome import RecoveryOutcome
from app.quality.project_gate import evaluate_project_gate
from app.utils.time import utc_now


@pytest.fixture
async def queue(tmp_path):
    # Import the production graph to register all referenced ORM tables, without starting services.
    import app.dependencies  # noqa: F401

    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'tasks.db'}",
        workspace_root=tmp_path / "jobs",
        local_access_root=tmp_path / "access",
    )
    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with factory() as session:
        session.add(
            AuditJob(
                id="task",
                requester_id="label",
                repo="/fixture",
                audit_mode="full",
                profile="python-basic",
                sandbox_backend="docker",
                sandbox_image="fixture",
                api_document_hash="hash",
                startup_command="python server.py",
                service_port=8000,
                status="queued",
                request_json={"frozen": True},
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )
        await session.commit()
    yield TaskQueue(factory, settings)
    await engine.dispose()


async def test_atomic_claim_has_one_winner(queue):
    results = await asyncio.gather(queue.claim("worker-a"), queue.claim("worker-b"))
    assert sum(r is not None for r in results) == 1
    assert (await queue.snapshot("task"))["claim_version"] == 1


async def test_queued_cancel_is_idempotent_and_unclaimable(queue):
    assert (await queue.cancel("task"))["status"] == "cancelled"
    assert (await queue.cancel("task"))["status"] == "cancelled"
    assert await queue.claim("worker") is None


async def test_running_cancel_revokes_commit_and_heartbeat(queue):
    execution = await queue.claim("worker")
    await queue.cancel("task")
    assert not await queue.heartbeat(execution, 123)
    async with queue.factory() as session:
        session.info["audit_execution"] = execution
        job = await session.get(AuditJob, "task")
        job.status = "passed"
        with pytest.raises(OwnershipLost):
            await session.commit()
        await session.rollback()
    assert (await queue.snapshot("task"))["status"] == "running"


async def test_expired_lease_cannot_be_renewed_or_requeued(queue):
    execution = await queue.claim("worker")
    async with queue.factory() as session:
        await session.execute(
            update(AuditJob).values(lease_expires_at=utc_now() - timedelta(seconds=1))
        )
        await session.commit()
    assert not await queue.heartbeat(execution, 123)
    assert await queue.expired() == ["task"]
    assert (await queue.snapshot("task"))["status"] == "interrupted"
    assert await queue.claim("worker") is None


@pytest.mark.parametrize("kind", ["status", "step", "artifact", "memory"])
async def test_stale_execution_cannot_publish_any_orm_result(queue, kind):
    execution = await queue.claim("worker")
    await queue.finish(execution, "interrupted")
    async with queue.factory() as session:
        session.info["audit_execution"] = execution
        if kind == "status":
            job = await session.get(AuditJob, "task")
            job.status = "passed"
        elif kind == "step":
            session.add(
                AuditStep(
                    id="old",
                    audit_id="task",
                    name="fake",
                    command="fake",
                    image="fake",
                    status="passed",
                )
            )
        elif kind == "artifact":
            session.add(
                AuditArtifact(
                    id="old",
                    audit_id="task",
                    artifact_type="report_json",
                    path="/fake",
                    created_at=utc_now(),
                )
            )
        else:
            session.add(
                RecoveryOutcome(
                    id="old",
                    audit_id="task",
                    execution_id=execution.execution_id,
                    repo_hash="fake",
                    signature_key="fake",
                    match_key="fake",
                    action="fake",
                    outcome="passed",
                    created_at=utc_now(),
                )
            )
        with pytest.raises(OwnershipLost):
            await session.commit()
        await session.rollback()
    async with queue.factory() as session:
        for model in (AuditStep, AuditArtifact, RecoveryOutcome):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
    assert (await queue.snapshot("task"))["status"] == "interrupted"


async def test_new_claim_version_fences_an_old_runner(queue):
    execution = await queue.claim("worker")
    async with queue.factory() as session:
        await session.execute(update(AuditJob).values(claim_version=2))
        await session.commit()
    assert not await queue.heartbeat(execution, 123)
    assert not await queue.finish(execution, "passed")


async def test_recovery_observations_are_idempotent_and_failure_downgrades(queue):
    async with queue.factory() as session:
        store = RecoveryMemoryStore(session, queue.settings)
        advisor = RecoveryAdvisor(store)
        signature = advisor.build_signature(
            stage="api_acceptance",
            category="SERVICE_READY_ERROR",
            error_pattern="service_not_ready",
            profile="python-basic",
            services={},
            setup_commands=[],
            startup_command="python server.py",
            environment_mode="temporary",
            provider="legacy",
            policy_version="local-recovery-v2",
        )
        params = dict(
            repo="project:fixture",
            signature=signature,
            action="rerun_acceptance_after_service_ready_wait",
            audit_id="task",
            duration_ms=1,
            runtime="python",
            framework=None,
            services=[],
        )
        await store.record_success(**params)
        assert (await store.record_success(**params))["duplicate"]
        await store.record_failure(
            repo=params["repo"],
            signature=signature,
            action=params["action"],
            audit_id="failed-task",
        )
        await store.record_failure(
            repo=params["repo"],
            signature=signature,
            action=params["action"],
            audit_id="failed-task",
        )
        assert await session.scalar(select(func.count()).select_from(RecoveryOutcome)) == 2
        records = await store.list_project_actions(repo=params["repo"], signature=signature)
        assert records[0]["success_count"] == 1
        records[0]["trust_level"] = "HIGH"
        records = await store.downgrade_failed(records, repo=params["repo"], signature=signature)
        assert records[0]["trust_level"] == "LOW" and records[0]["failure_count"] == 1


@pytest.mark.parametrize("status", ["cancelled", "timed_out", "interrupted", "error"])
def test_abnormal_status_cannot_pass_gate_with_old_success(status):
    gate = evaluate_project_gate(
        audit_id="task",
        policy={},
        comparison={"baseline_audit_id": "base", "comparable": True},
        dispositions=[],
        api_results=[{"passed": True}],
        api_executed=True,
        scan_status="success",
        evidence_path=None,
        trusted_evidence={"state": "verified"},
        execution_status=status,
    )
    assert gate["status"] == "fail"


def test_unfinished_cleanup_blocks_gate():
    gate = evaluate_project_gate(
        audit_id="task",
        policy={},
        comparison={"baseline_audit_id": "base", "comparable": True},
        dispositions=[],
        api_results=[{"passed": True}],
        api_executed=True,
        scan_status="success",
        evidence_path=None,
        execution_status="passed",
        execution={"cleanup": {"status": "failed"}},
    )
    assert gate["status"] == "fail"


def test_frozen_disabled_request_can_be_validated_again():
    from app.execution.queue import freeze_request
    from app.schemas.audit import AuditCreateRequest

    request = AuditCreateRequest(
        requester_id="fixture",
        repo="/fixture",
        audit_mode="full",
        llm_policy="disabled",
        api_document_markdown="# Health",
    )
    assert AuditCreateRequest.model_validate(freeze_request(request)).llm_policy == "disabled"


def test_migration_preserves_history_and_marks_unsafe_old_jobs(tmp_path):
    import os
    import sqlite3
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "upgrade.db"
    env = {**os.environ, "DATABASE_URL": "sqlite+aiosqlite:///" + str(database)}
    command = [str(root / ".venv/bin/alembic"), "upgrade"]
    subprocess.run([*command, "20261106_0004"], cwd=root, env=env, capture_output=True, check=True)
    with sqlite3.connect(database) as db:
        for status in ("running", "queued", "passed"):
            db.execute(
                """INSERT INTO audit_jobs
            (id,requester_id,repo,audit_mode,api_document_hash,startup_command,service_port,profile,
             sandbox_backend,sandbox_image,status,summary,risk_level,created_at,updated_at)
            VALUES (?,?,?,'full','hash','python app.py',8000,'python-basic','docker','fixture',?,
                    '{}','unknown','2026-11-06','2026-11-06')""",
                (status, "fixture", "/fixture", status),
            )
    subprocess.run([*command, "head"], cwd=root, env=env, capture_output=True, check=True)
    with sqlite3.connect(database) as db:
        assert dict(db.execute("SELECT id,status FROM audit_jobs")) == {
            "running": "interrupted",
            "queued": "error",
            "passed": "passed",
        }
        assert db.execute("SELECT count(*) FROM recovery_outcomes").fetchone()[0] == 0


async def test_overall_deadline_fences_commits_before_next_heartbeat(queue):
    queue.settings.worker_task_timeout_seconds = 2
    execution = await queue.claim("worker")
    async with queue.factory() as session:
        await session.execute(
            update(AuditJob).values(execution_started_at=utc_now() - timedelta(seconds=3))
        )
        await session.commit()
    async with queue.factory() as session:
        session.info["audit_execution"] = execution
        job = await session.get(AuditJob, "task")
        job.status = "passed"
        with pytest.raises(OwnershipLost):
            await session.commit()
        await session.rollback()


def test_cli_cancel_and_abnormal_terminals(capsys):
    from app.cli.formatters import is_terminal_status
    from app.cli.main import main

    class Client:
        def cancel_audit(self, audit_id):
            assert audit_id == "fixture"
            return {"status": "running", "cancel_requested": True}

    assert main(["cancel", "--audit-id", "fixture"], client=Client()) == 0
    assert '"cancel_requested": true' in capsys.readouterr().out
    assert all(is_terminal_status(s) for s in ("cancelled", "timed_out", "interrupted"))


async def test_abnormal_report_closes_open_steps_and_keeps_evidence(queue):
    from app.worker import publish

    execution = await queue.claim("worker")
    async with queue.factory() as session:
        session.add(
            AuditStep(
                id="step",
                audit_id="task",
                name="slow",
                command="sleep",
                image="fixture",
                status="running",
            )
        )
        await session.commit()
    await queue.finish(execution, "cancelled")
    await publish(
        queue.factory,
        queue.settings,
        "task",
        execution.execution_id,
        {"status": "passed", "deleted": []},
    )
    async with queue.factory() as session:
        step = await session.get(AuditStep, "step")
        assert step.status == "cancelled" and step.completed_at
    report = (
        queue.settings.workspace_root / "task/executions" / execution.execution_id / "report.md"
    )
    assert "任务执行与收尾" in report.read_text()
    assert "task_terminal" in (report.parent / "execution-events.jsonl").read_text()


async def test_default_worker_concurrency_one_queues_additional_jobs(queue, monkeypatch):
    from app.worker import Worker

    async with queue.factory() as session:
        for number in range(2):
            session.add(
                AuditJob(
                    id=f"extra-{number}",
                    requester_id="fixture",
                    repo="/fixture",
                    audit_mode="full",
                    profile="python-basic",
                    sandbox_backend="docker",
                    sandbox_image="fixture",
                    api_document_hash="hash",
                    startup_command="python server.py",
                    service_port=8000,
                    status="queued",
                    request_json={"frozen": True},
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
            )
        await session.commit()
    worker = Worker(queue.factory, queue.settings)
    worker.settings.worker_poll_seconds = 0.1
    active = peak = completed = 0

    async def no_reap():
        pass

    async def execute(execution):
        nonlocal active, peak, completed
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        await queue.finish(execution, "passed")
        active -= 1
        completed += 1
        if completed == 3:
            worker.stopping.set()

    monkeypatch.setattr(worker, "reap", no_reap)
    monkeypatch.setattr(worker, "execute", execute)
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", lambda *args: None)
    await asyncio.wait_for(worker.serve(), 5)
    assert peak == 1 and completed == 3


async def test_existing_cleanup_skips_docker_and_removes_only_transient_files(queue, monkeypatch):
    from app.execution.resources import cleanup
    from app.security.files import private_directory, write_private

    def forbidden(*args, **kwargs):
        raise AssertionError("existing environment must not contact Docker")

    monkeypatch.setattr("app.execution.resources.docker.from_env", forbidden)
    attempt = private_directory(queue.settings.evidence_root / "audit" / "attempt")
    private_directory(attempt / "input")
    write_private(attempt / "manifest.json", {"binding": {"execution_id": "run"}})
    write_private(attempt / "input/worker.json", "{}")
    write_private(attempt / "result.json", "{}")
    scratch = queue.settings.workspace_root / "task/executions/run/scratch"
    scratch.mkdir(parents=True)
    (scratch / "temporary").write_text("temp")
    result = await cleanup(queue.settings, "run", request={"environment": {"mode": "existing"}})
    assert result["status"] == "passed" and result["docker"]["status"] == "not_required"
    assert not scratch.exists() and not (attempt / "input/worker.json").exists()
    assert (attempt / "manifest.json").exists() and (attempt / "result.json").exists()


async def test_docker_discovery_failure_still_cleans_host_scratch(queue, monkeypatch):
    from app.execution.resources import cleanup

    def unavailable(*args, **kwargs):
        raise RuntimeError("Docker unavailable")

    monkeypatch.setattr("app.execution.resources.docker.from_env", unavailable)
    scratch = queue.settings.workspace_root / "task/executions/run/scratch"
    scratch.mkdir(parents=True)
    result = await cleanup(queue.settings, "run", request={"environment": {"mode": "temporary"}})
    assert result["status"] == "failed"
    assert result["errors"] == [{"type": "discovery", "error": "RuntimeError"}]
    assert not scratch.exists()


async def test_cleanup_retry_restores_original_outcome_and_evidence(queue):
    from app.worker import publish

    execution = await queue.claim("worker")
    evidence = {"state": "verified", "reference": {"audit_id": "task", "attempt_id": "fixture"}}
    async with queue.factory() as session:
        job = await session.get(AuditJob, "task")
        job.summary = {"passed": True, "trusted_evidence": evidence}
        await session.commit()
    await queue.finish(execution, "passed")
    for _ in range(2):
        await publish(
            queue.factory,
            queue.settings,
            "task",
            execution.execution_id,
            {"status": "failed", "errors": ["timeout"]},
        )
    assert (await queue.snapshot("task"))["status"] == "error"
    await publish(
        queue.factory,
        queue.settings,
        "task",
        execution.execution_id,
        {"status": "passed", "errors": []},
    )
    async with queue.factory() as session:
        job = await session.get(AuditJob, "task")
        assert job.status == "passed" and job.error_type is None and job.error_message is None
        assert job.summary["trusted_evidence"] == evidence and job.summary["passed"] is True
    report = (
        queue.settings.workspace_root / "task/executions" / execution.execution_id / "report.json"
    )
    import json

    assert json.loads(report.read_text())["status"] == "passed"


async def test_publish_saves_conclusion_when_narrative_fails(queue, monkeypatch):
    from app.worker import publish

    async def timed_out(*_args, **_kwargs):
        raise RuntimeError("model timed out")

    monkeypatch.setattr("app.analysis.narrative.publish_narrative", timed_out)
    execution = await queue.claim("worker")
    await queue.finish(execution, "passed")
    await publish(
        queue.factory,
        queue.settings,
        "task",
        execution.execution_id,
        {"status": "passed", "deleted": []},
    )
    async with queue.factory() as session:
        job = await session.get(AuditJob, "task")
        assert job.summary["delivery_verdict"] in {"通过", "未通过", "还不能通过", "审计未完成"}
        assert job.summary["gate_status"]
        assert "report_export" in job.summary


async def test_successful_cleanup_does_not_erase_execution_error(queue):
    from app.worker import publish

    execution = await queue.claim("worker")
    await queue.finish(execution, "error")
    async with queue.factory() as session:
        job = await session.get(AuditJob, "task")
        job.error_type = "ExecutionError"
        job.error_message = "original error"
        await session.commit()
    await publish(
        queue.factory,
        queue.settings,
        "task",
        execution.execution_id,
        {"status": "passed", "errors": []},
    )
    async with queue.factory() as session:
        job = await session.get(AuditJob, "task")
        assert job.status == "error" and job.error_message == "original error"
