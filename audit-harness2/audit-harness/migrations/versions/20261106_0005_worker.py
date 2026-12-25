"""Persist task ownership and recovery outcomes; support existing create_all installs."""

import sqlalchemy as sa
from alembic import op

revision = "20261106_0005"
down_revision = "20261106_0004"
branch_labels = None
depends_on = None


def upgrade():
    from app.models.audit_job import AuditJob
    from app.models.recovery_outcome import RecoveryOutcome

    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("audit_jobs")}
    defaults = {
        "claim_version": "0",
        "cancel_requested": "0",
        "stage": "'queued'",
        "cleanup": "'{}'",
    }
    names = [
        "request_json",
        "execution_id",
        "worker_id",
        "claim_version",
        "lease_expires_at",
        "heartbeat_at",
        "execution_started_at",
        "cancel_requested",
        "stage",
        "runner_pid",
        "cleanup",
    ]
    for name in names:
        if name not in columns:
            column = AuditJob.__table__.c[name]
            op.add_column(
                "audit_jobs",
                sa.Column(
                    name, column.type, nullable=column.nullable, server_default=defaults.get(name)
                ),
            )
    RecoveryOutcome.__table__.create(bind, checkfirst=True)
    # No safe request snapshot or lease exists for historical in-flight work.
    bind.execute(
        sa.text(
            "UPDATE audit_jobs SET status='interrupted', stage='legacy_interrupted', "
            'cleanup=\'{"status":"manual_review"}\' '
            "WHERE status IN ('running','retrying') AND execution_id IS NULL"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE audit_jobs SET status='error', stage='missing_request' "
            "WHERE status='queued' AND request_json IS NULL"
        )
    )


def downgrade():
    raise RuntimeError("Worker ownership records require an explicit archival migration")
