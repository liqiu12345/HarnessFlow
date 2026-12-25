"""Read existing memory for explanations only; never recommend or execute recovery."""

from pathlib import Path

from sqlalchemy import select

from app.memory.recovery_memory import RecoveryMemoryStore
from app.models.project_recovery_memory import ProjectRecoveryMemory
from app.services.project_analysis_service import sanitized_materials


async def explanation_memory(job, report, session, settings):
    records = [
        {
            "id": "current-execution",
            "source": "controller",
            "audit_id": job.id,
            "execution_id": job.execution_id,
            "status": job.status,
            "recovery": report.get("recovery") or {},
            "cleanup": report.get("execution", {}).get("cleanup", {}),
        }
    ]
    root = Path(job.workspace_path) if job.workspace_path else None
    if root:
        for name in ("PROJECT.md", "KNOWN_ISSUES.md"):
            path = root / ".audit-harness" / name
            if path.is_file() and not path.is_symlink() and path.stat().st_size <= 8000:
                cleaned = sanitized_materials({"files": {name: path.read_text()}}, settings)
                records.append(
                    {
                        "id": name,
                        "source": "project_declaration",
                        "applicability": "reference_only",
                        "text": cleaned["files"][name],
                    }
                )
    signature = (report.get("recovery") or {}).get("decision", {}).get("signature") or {}
    if signature.get("key") and session is not None:
        repo = "project:" + job.project_id if job.project_id else job.repo
        rows = await session.scalars(
            select(ProjectRecoveryMemory)
            .where(
                ProjectRecoveryMemory.repo_hash == RecoveryMemoryStore.repo_hash(repo),
                ProjectRecoveryMemory.signature_key == signature["key"],
            )
            .order_by(ProjectRecoveryMemory.updated_at.desc())
            .limit(3)
        )
        for row in rows:
            records.append(
                {
                    "id": row.memory_id,
                    "source": row.source,
                    "kind": "historical_recovery",
                    "action": row.action,
                    "success_count": row.success_count,
                    "policy_version": signature.get("policy_version"),
                    "applicability": "historical_reference_not_current_success",
                }
            )
    return records
