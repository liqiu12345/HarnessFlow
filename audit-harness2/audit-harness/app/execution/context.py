"""A task runner's immutable identity; guard all ORM commits in the same transaction."""

import hashlib
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import event, update
from sqlalchemy.orm import Session

from app.models.audit_job import AuditJob
from app.utils.time import utc_now


class OwnershipLost(RuntimeError):
    pass


@dataclass
class Execution:
    audit_id: str
    execution_id: str
    worker_id: str
    version: int
    instance: str
    stage: str = "preparing"
    task_timeout_seconds: float = 900


current: ContextVar[Execution | None] = ContextVar("audit_execution", default=None)


def instance_id(settings):
    return hashlib.sha256(
        (settings.database_url + str(settings.workspace_root.resolve())).encode()
    ).hexdigest()[:24]


def job_directory(settings, audit_id):
    root = settings.workspace_root / audit_id
    execution = current.get()
    return root / "executions" / execution.execution_id if execution else root


def labels():
    execution = current.get()
    if not execution:
        return {}
    return {
        "audit-harness.instance": execution.instance,
        "audit-harness.execution": execution.execution_id,
    }


def phase(name):
    if execution := current.get():
        execution.stage = name


def guarded_update(execution):
    return (
        update(AuditJob)
        .where(
            AuditJob.id == execution.audit_id,
            AuditJob.execution_id == execution.execution_id,
            AuditJob.worker_id == execution.worker_id,
            AuditJob.claim_version == execution.version,
            AuditJob.lease_expires_at > utc_now(),
            AuditJob.cancel_requested.is_(False),
            AuditJob.execution_started_at
            > utc_now() - timedelta(seconds=execution.task_timeout_seconds),
            AuditJob.status.in_(["running", "retrying", "passed", "failed", "error"]),
        )
        .values(stage=execution.stage)
        .execution_options(synchronize_session=False)
    )


@event.listens_for(Session, "before_commit")
def fence_commit(session):
    execution = session.info.get("audit_execution")
    if execution is None:
        return
    with session.no_autoflush:
        result = session.execute(guarded_update(execution))
    if result.rowcount != 1:
        raise OwnershipLost("task execution no longer owns the lease")
