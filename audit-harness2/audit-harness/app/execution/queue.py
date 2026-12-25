"""Small database queue. Claiming and fencing use conditional writes, never read-then-set."""

import uuid
from datetime import timedelta

from sqlalchemy import select, update

from app.core.exceptions import AuditNotFoundError
from app.execution.context import Execution, instance_id
from app.models.audit_job import AuditJob
from app.utils.time import utc_now

TERMINAL = {"passed", "failed", "error", "cancelled", "timed_out", "interrupted"}


class TaskQueue:
    def __init__(self, factory, settings):
        self.factory, self.settings = factory, settings

    async def claim(self, worker_id):
        now = utc_now()
        candidate = (
            select(AuditJob.id)
            .where(
                AuditJob.status == "queued",
                AuditJob.request_json.is_not(None),
                AuditJob.cancel_requested.is_(False),
            )
            .order_by(AuditJob.created_at, AuditJob.id)
            .limit(1)
            .scalar_subquery()
        )
        execution_id = uuid.uuid4().hex
        async with self.factory() as session:
            result = await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.id == candidate,
                    AuditJob.status == "queued",
                    AuditJob.cancel_requested.is_(False),
                )
                .values(
                    status="running",
                    stage="preparing",
                    worker_id=worker_id,
                    execution_id=execution_id,
                    claim_version=AuditJob.claim_version + 1,
                    heartbeat_at=now,
                    execution_started_at=now,
                    lease_expires_at=now + timedelta(seconds=self.settings.worker_lease_seconds),
                    cleanup={"status": "pending"},
                    updated_at=now,
                )
                .returning(AuditJob.id, AuditJob.claim_version)
            )
            row = result.first()
            await session.commit()
        return (
            Execution(
                row.id,
                execution_id,
                worker_id,
                row.claim_version,
                instance_id(self.settings),
                task_timeout_seconds=self.settings.worker_task_timeout_seconds,
            )
            if row
            else None
        )

    async def heartbeat(self, execution, pid):
        now = utc_now()
        async with self.factory() as session:
            result = await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.id == execution.audit_id,
                    AuditJob.execution_id == execution.execution_id,
                    AuditJob.worker_id == execution.worker_id,
                    AuditJob.claim_version == execution.version,
                    AuditJob.lease_expires_at > now,
                    AuditJob.cancel_requested.is_(False),
                )
                .values(
                    heartbeat_at=now,
                    runner_pid=pid,
                    lease_expires_at=now + timedelta(seconds=self.settings.worker_lease_seconds),
                )
            )
            await session.commit()
            return result.rowcount == 1

    async def snapshot(self, audit_id):
        async with self.factory() as session:
            job = await session.get(AuditJob, audit_id)
            if job is None:
                raise AuditNotFoundError("audit job not found")
            return {
                name: getattr(job, name)
                for name in (
                    "id",
                    "status",
                    "execution_id",
                    "worker_id",
                    "claim_version",
                    "stage",
                    "lease_expires_at",
                    "cancel_requested",
                    "runner_pid",
                    "cleanup",
                    "request_json",
                )
            }

    async def cancel(self, audit_id):
        async with self.factory() as session:
            await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.id == audit_id,
                    AuditJob.status == "queued",
                )
                .values(
                    status="cancelled",
                    stage="queued",
                    cancel_requested=True,
                    completed_at=utc_now(),
                    cleanup={"status": "passed", "deleted": []},
                )
            )
            await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.id == audit_id,
                    AuditJob.status.in_(["running", "retrying"]),
                )
                .values(cancel_requested=True)
            )
            await session.commit()
        return await self.snapshot(audit_id)

    async def finish(self, execution, status):
        async with self.factory() as session:
            result = await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.id == execution.audit_id,
                    AuditJob.execution_id == execution.execution_id,
                    AuditJob.worker_id == execution.worker_id,
                    AuditJob.claim_version == execution.version,
                )
                .values(
                    status=status,
                    worker_id=None,
                    lease_expires_at=None,
                    completed_at=utc_now(),
                    updated_at=utc_now(),
                )
            )
            await session.commit()
            return result.rowcount == 1

    async def expired(self):
        async with self.factory() as session:
            result = await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.worker_id.is_not(None),
                    AuditJob.lease_expires_at <= utc_now(),
                )
                .values(
                    status="interrupted",
                    worker_id=None,
                    lease_expires_at=None,
                    completed_at=utc_now(),
                    cleanup={"status": "pending"},
                )
                .returning(AuditJob.id)
            )
            ids = list(result.scalars())
            # Existing installations can contain pre-Worker in-flight jobs.
            await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.status.in_(["running", "retrying"]),
                    AuditJob.execution_id.is_(None),
                )
                .values(
                    status="interrupted",
                    stage="legacy_interrupted",
                    completed_at=utc_now(),
                    cleanup={
                        "status": "manual_review",
                        "reason": "legacy resource ownership is unknown",
                    },
                )
            )
            await session.execute(
                update(AuditJob)
                .where(
                    AuditJob.status == "queued",
                    AuditJob.request_json.is_(None),
                )
                .values(status="error", stage="missing_request", completed_at=utc_now())
            )
            await session.commit()
            return ids

    async def pending_cleanup(self):
        async with self.factory() as session:
            result = await session.execute(
                select(AuditJob).where(
                    AuditJob.worker_id.is_(None),
                    AuditJob.execution_id.is_not(None),
                    AuditJob.status.in_(TERMINAL),
                )
            )
            return [j.id for j in result.scalars() if j.cleanup.get("status") != "passed"]


def freeze_request(request):
    # Disabled mock fields are rejected when explicitly present in the public schema.
    exclude = (
        {"llm_mock_profile", "llm_mock_rules", "llm_mock_fallback"}
        if request.llm_policy == "disabled"
        else set()
    )
    return request.model_dump(mode="json", exclude=exclude)
