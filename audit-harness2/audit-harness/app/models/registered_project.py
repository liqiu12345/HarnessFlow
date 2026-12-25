"""Registered project identity for full-audit baselines."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RegisteredProject(Base):
    """One audited repository, identified independently of its checkout path."""

    __tablename__ = "projects"

    project_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    environment_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    environment_version: Mapped[int] = mapped_column(default=0, server_default="0")
    name: Mapped[str] = mapped_column(String(255))
    git_remote: Mapped[str | None] = mapped_column(Text, nullable=True)
    root_commits: Mapped[list] = mapped_column(JSON, default=list)
    last_path: Mapped[str] = mapped_column(Text)
    baseline_audit_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
