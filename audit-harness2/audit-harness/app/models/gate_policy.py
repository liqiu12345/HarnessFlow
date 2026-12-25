"""Versioned quality policy bound to one project."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class GatePolicy(Base):
    """One saved version of a project's delivery policy."""

    __tablename__ = "project_gate_policies"
    __table_args__ = (
        UniqueConstraint("project_id", "version", name="uq_gate_policy_project_version"),
    )

    policy_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
