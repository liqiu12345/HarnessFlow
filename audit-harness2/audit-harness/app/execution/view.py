"""Stable non-secret execution fields shared by API and reports."""


def execution_data(job):
    return {
        "execution_id": job.execution_id,
        "worker_id": job.worker_id,
        "claim_version": job.claim_version,
        "stage": job.stage,
        "cancel_requested": job.cancel_requested,
        "stopping": job.cancel_requested and job.status in {"running", "retrying"},
        "started_at": job.execution_started_at.isoformat() if job.execution_started_at else None,
        "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None,
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
        "cleanup": job.cleanup or {},
    }
