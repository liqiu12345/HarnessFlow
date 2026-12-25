"""Persist project environment defaults, including installations using create_all."""

import sqlalchemy as sa
from alembic import op

revision = "20261106_0004"
down_revision = "20260713_0003"
branch_labels = None
depends_on = None


def upgrade():
    from app.db.base import Base
    from app.models.finding_disposition import FindingDisposition
    from app.models.gate_policy import GatePolicy
    from app.models.registered_project import RegisteredProject

    bind = op.get_bind()
    # Project tables predate their first migration and were created by init_db.
    Base.metadata.create_all(
        bind,
        tables=[RegisteredProject.__table__, FindingDisposition.__table__, GatePolicy.__table__],
        checkfirst=True,
    )
    # Backfill the project linkage introduced by the baseline feature, which
    # earlier create_all installations already have but old migrations omitted.
    audit_columns = {c["name"] for c in sa.inspect(bind).get_columns("audit_jobs")}
    if "project_id" not in audit_columns:
        with op.batch_alter_table("audit_jobs") as batch:
            batch.add_column(sa.Column("project_id", sa.String(36), nullable=True))
            batch.create_index("ix_audit_jobs_project_id", ["project_id"])
    columns = {c["name"] for c in sa.inspect(bind).get_columns("projects")}
    with op.batch_alter_table("projects") as batch:
        if "environment_config" not in columns:
            batch.add_column(sa.Column("environment_config", sa.JSON(), nullable=True))
        if "environment_version" not in columns:
            batch.add_column(
                sa.Column("environment_version", sa.Integer(), nullable=False, server_default="0")
            )


def downgrade():
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("environment_version")
        batch.drop_column("environment_config")
