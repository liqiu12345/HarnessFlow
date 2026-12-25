"""Register projects and keep their baseline, waivers, and policies."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AuditNotFoundError, InvalidInputError
from app.models.finding_disposition import FindingDisposition
from app.models.gate_policy import GatePolicy
from app.models.registered_project import RegisteredProject
from app.projects.paths import read_git_identity, resolve_repo
from app.utils.id_generator import generate_id
from app.utils.time import utc_now

WAIVER_STATUSES = {"pending_review", "pending_fix", "false_positive", "risk_accepted"}
DEFAULT_POLICY = {
    "schema": "audit-judgment-v2",
    "judgment": "current_checks",
    "new_unwaived_high_max": 0,
    "critical_api_must_pass": True,
    "require_skipped_local_checks": False,
    "require_verified_deployment": False,
}


class ProjectService:
    """Persistence for project identity and the records hanging off it."""

    def __init__(self, session: AsyncSession, settings: Settings):
        self.session = session
        self.settings = settings

    async def register(self, *, name: str, repo: str) -> RegisteredProject:
        """Create a project from a checkout inside the allowed root."""
        path = resolve_repo(
            repo,
            self.settings.audit_repo_root,
            protected=(
                self.settings.local_access_root,
                self.settings.evidence_root,
                self.settings.workspace_root,
                self.settings.workspace_root.parent / "inputs",
            ),
        )
        remote, roots = read_git_identity(path)
        existing = await self.session.scalar(
            select(RegisteredProject).where(RegisteredProject.last_path == str(path))
        )
        if existing is not None:
            if (existing.git_remote and remote != existing.git_remote) or (
                not existing.git_remote and roots != list(existing.root_commits)
            ):
                raise InvalidInputError("该路径的仓库身份已变化，请显式登记新的项目路径")
            return existing
        project = RegisteredProject(
            project_id=generate_id(),
            name=name,
            git_remote=remote,
            root_commits=roots,
            last_path=str(path),
            baseline_audit_id=None,
            created_at=utc_now(),
        )
        self.session.add(project)
        await self.session.commit()
        await self.session.refresh(project)
        return project

    async def get(self, project_id: str) -> RegisteredProject:
        project = await self.session.get(RegisteredProject, project_id)
        if project is None:
            raise AuditNotFoundError("project not found")
        return project

    async def set_environment(self, project_id: str, environment) -> RegisteredProject:
        project = await self.get(project_id)
        project.environment_config = environment.model_dump(mode="json") if environment else None
        project.environment_version = (project.environment_version or 0) + 1
        await self.session.commit()
        await self.session.refresh(project)
        return project

    async def verify_checkout(self, project_id: str, repo: str) -> RegisteredProject:
        """Accept another directory of the same repository and remember its path."""
        project = await self.get(project_id)
        path = resolve_repo(
            repo,
            self.settings.audit_repo_root,
            protected=(
                self.settings.local_access_root,
                self.settings.evidence_root,
                self.settings.workspace_root,
                self.settings.workspace_root.parent / "inputs",
            ),
        )
        remote, roots = read_git_identity(path)
        if project.git_remote:
            if remote != project.git_remote:
                raise InvalidInputError("git remote does not match the registered project")
        elif roots != list(project.root_commits):
            raise InvalidInputError("git root commits do not match the registered project")
        project.last_path = str(path)
        await self.session.commit()
        await self.session.refresh(project)
        return project

    async def set_baseline(self, project_id: str, audit: object) -> RegisteredProject:
        """Pin a finished full audit whose scan completed successfully."""
        project = await self.get(project_id)
        if getattr(audit, "project_id", None) != project_id:
            raise InvalidInputError("audit does not belong to this project")
        if getattr(audit, "audit_mode", None) != "full":
            raise InvalidInputError("only a full audit can be the baseline")
        if getattr(audit, "status", None) not in {"passed", "failed"}:
            raise InvalidInputError("baseline audit has not finished")
        review = (getattr(audit, "summary", None) or {}).get("code_review") or {}
        if review.get("scan_status") != "success":
            raise InvalidInputError("baseline audit scan did not succeed")
        project.baseline_audit_id = audit.id
        await self.session.commit()
        await self.session.refresh(project)
        return project

    async def upsert_disposition(
        self,
        *,
        project_id: str,
        fingerprint: str,
        status: str,
        actor: str,
        reason: str | None,
        expires_at: datetime | None,
    ) -> FindingDisposition:
        """Replace the current disposition for one fingerprint."""
        await self.get(project_id)
        if status not in WAIVER_STATUSES:
            raise InvalidInputError("unknown disposition status")
        if not actor:
            raise InvalidInputError("actor is required")
        if status in {"false_positive", "risk_accepted"} and (not reason or expires_at is None):
            raise InvalidInputError("waiver requires a reason and expiry")
        existing = await self._disposition(project_id, fingerprint)
        now = utc_now()
        if existing is None:
            existing = FindingDisposition(
                id=generate_id(),
                project_id=project_id,
                fingerprint=fingerprint,
                status=status,
                reason=reason,
                actor=actor,
                expires_at=expires_at,
                updated_at=now,
            )
            self.session.add(existing)
        else:
            existing.status = status
            existing.reason = reason
            existing.actor = actor
            existing.expires_at = expires_at
            existing.updated_at = now
        await self.session.commit()
        await self.session.refresh(existing)
        return existing

    async def list_dispositions(self, project_id: str) -> list[FindingDisposition]:
        await self.get(project_id)
        result = await self.session.execute(
            select(FindingDisposition)
            .where(FindingDisposition.project_id == project_id)
            .order_by(FindingDisposition.updated_at.desc())
        )
        return list(result.scalars().all())

    async def add_policy(self, project_id: str, content: dict | None = None) -> GatePolicy:
        """Append the next policy version without deleting older ones."""
        await self.get(project_id)
        current = await self.latest_policy(project_id)
        policy = GatePolicy(
            policy_id=generate_id(),
            project_id=project_id,
            version=(current.version + 1) if current else 1,
            content=content or DEFAULT_POLICY,
            created_at=utc_now(),
        )
        self.session.add(policy)
        await self.session.commit()
        await self.session.refresh(policy)
        return policy

    async def latest_policy(self, project_id: str) -> GatePolicy | None:
        result = await self.session.execute(
            select(GatePolicy)
            .where(GatePolicy.project_id == project_id)
            .order_by(GatePolicy.version.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _disposition(self, project_id: str, fingerprint: str) -> FindingDisposition | None:
        result = await self.session.execute(
            select(FindingDisposition).where(
                FindingDisposition.project_id == project_id,
                FindingDisposition.fingerprint == fingerprint,
            )
        )
        return result.scalar_one_or_none()
