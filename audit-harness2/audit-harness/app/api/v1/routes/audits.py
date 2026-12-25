"""Audit task HTTP endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.exceptions import AuditNotFoundError
from app.dependencies import get_audit_service
from app.execution.view import execution_data
from app.schemas.audit import (
    AuditArtifactContentData,
    AuditArtifactListData,
    AuditArtifactSummary,
    AuditCreateData,
    AuditCreateRequest,
    AuditListData,
    AuditListItem,
    AuditReportData,
    AuditStatusData,
    AuditStepSummary,
)
from app.schemas.common import ApiResponse
from app.security.artifacts import PUBLIC_TYPES
from app.services.audit_service import AuditService
from app.services.report_service import ReportService


async def project_names(service, project_ids):
    from sqlalchemy import select

    from app.models.registered_project import RegisteredProject

    if not project_ids:
        return {}
    rows = await service.session.execute(
        select(
            RegisteredProject.project_id,
            RegisteredProject.name,
            RegisteredProject.baseline_audit_id,
        ).where(RegisteredProject.project_id.in_(project_ids))
    )
    return {
        project_id: (name, baseline_audit_id) for project_id, name, baseline_audit_id in rows.all()
    }


def task_scope(job):
    manifest = (job.summary or {}).get("input_manifest") or {}
    return (
        manifest.get("scope")
        or (job.request_json or {}).get("source_scope")
        or ("full" if job.audit_mode == "full" else None)
    )


router = APIRouter(prefix="/audits", tags=["audits"])


@router.post("", response_model=ApiResponse[AuditCreateData])
async def create_audit(
    request: AuditCreateRequest,
    http_request: Request,
    service: Annotated[AuditService, Depends(get_audit_service)],
) -> ApiResponse[AuditCreateData]:
    """Persist a queued task; the independent Worker executes it."""
    from fastapi.responses import JSONResponse

    from app.core.exceptions import InvalidInputError

    try:
        job = await service.create(request, principal=http_request.state.local_principal)
    except InvalidInputError as exc:
        if not request.source_scope:
            raise
        return JSONResponse(
            status_code=400, content={"code": exc.code, "msg": str(exc)[:1000], "data": None}
        )
    return ApiResponse(
        data=AuditCreateData(
            audit_id=job.id,
            status=job.status,
            created_at=job.created_at,
        )
    )


@router.post("/{audit_id}/cancel", response_model=ApiResponse[dict])
async def cancel_audit(
    audit_id: str,
    service: Annotated[AuditService, Depends(get_audit_service)],
):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.execution.queue import TaskQueue

    queue = TaskQueue(
        async_sessionmaker(service.session.bind, expire_on_commit=False), service.settings
    )
    row = await queue.cancel(audit_id)
    return ApiResponse(
        data={
            "audit_id": audit_id,
            "status": row["status"],
            "cancel_requested": row["cancel_requested"],
        }
    )


@router.get("", response_model=ApiResponse[AuditListData])
async def list_audits(
    service: Annotated[AuditService, Depends(get_audit_service)],
    project_id: str | None = Query(default=None, min_length=1, max_length=36),
    requester_id: str | None = Query(default=None, min_length=1, max_length=255),
    status: str | None = Query(default=None, min_length=1, max_length=50),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ApiResponse[AuditListData]:
    """List audit tasks for dashboards and manual polling tools."""
    jobs, total = await service.list(
        project_id=project_id,
        requester_id=requester_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    projects = await project_names(service, {job.project_id for job in jobs if job.project_id})
    from app.quality.readable import delivery_record

    conclusions = {job.id: delivery_record(ReportService().build(job)) for job in jobs}
    return ApiResponse(
        data=AuditListData(
            total=total,
            limit=limit,
            offset=offset,
            items=[
                AuditListItem(
                    project_id=job.project_id,
                    project_name=(projects.get(job.project_id) or (None, None))[0],
                    baseline_audit_id=(projects.get(job.project_id) or (None, None))[1],
                    source_scope=task_scope(job),
                    gate_status=conclusions[job.id].get("gate_status"),
                    delivery_verdict=conclusions[job.id].get("delivery_verdict"),
                    audit_id=job.id,
                    requester_id=job.requester_id,
                    audit_mode=job.audit_mode,
                    status=job.status,
                    risk_level=job.risk_level,
                    profile=job.profile,
                    created_at=job.created_at,
                    updated_at=job.updated_at,
                )
                for job in jobs
            ],
        )
    )


@router.get("/{audit_id}", response_model=ApiResponse[AuditStatusData])
async def get_audit(
    audit_id: str,
    service: Annotated[AuditService, Depends(get_audit_service)],
) -> ApiResponse[AuditStatusData]:
    """Return task status, summary, and per-step execution state."""
    job = await service.get(audit_id)
    projects = await project_names(service, {job.project_id} if job.project_id else set())
    return ApiResponse(
        data=AuditStatusData(
            project_id=job.project_id,
            project_name=(projects.get(job.project_id) or (None, None))[0],
            source_scope=task_scope(job),
            input_manifest={
                k: v
                for k, v in ((job.summary or {}).get("input_manifest") or {}).items()
                if k in {"scope", "head", "base_commit", "start_commit", "excluded_untracked"}
            },
            audit_id=job.id,
            requester_id=job.requester_id,
            audit_mode=job.audit_mode,
            llm_policy=job.summary.get("llm_policy", "unknown"),
            status=job.status,
            profile=job.profile,
            summary={**job.summary, "execution": execution_data(job)},
            steps=[
                AuditStepSummary(
                    step_id=step.id,
                    name=step.name,
                    command=step.command,
                    status=step.status,
                    exit_code=step.exit_code,
                    duration_ms=step.duration_ms,
                )
                for step in job.steps
            ],
            created_at=job.created_at,
            updated_at=job.updated_at,
        )
    )


@router.get(
    "/{audit_id}/artifacts",
    response_model=ApiResponse[AuditArtifactListData],
)
async def list_audit_artifacts(
    audit_id: str,
    service: Annotated[AuditService, Depends(get_audit_service)],
) -> ApiResponse[AuditArtifactListData]:
    """List files produced by an audit, such as reports and frozen test suites."""
    job = await service.get(audit_id)
    return ApiResponse(
        data=AuditArtifactListData(
            audit_id=job.id,
            artifacts=[
                AuditArtifactSummary(
                    artifact_type=artifact.artifact_type,
                    path=artifact.path,
                    metadata=artifact.metadata_json,
                    created_at=artifact.created_at,
                )
                for artifact in job.artifacts
                if artifact.artifact_type in PUBLIC_TYPES
            ],
        )
    )


@router.get(
    "/{audit_id}/artifacts/{artifact_type}",
    response_model=ApiResponse[AuditArtifactContentData],
)
async def get_audit_artifact_content(
    audit_id: str,
    artifact_type: str,
    service: Annotated[AuditService, Depends(get_audit_service)],
) -> ApiResponse[AuditArtifactContentData]:
    """Return the text content of one registered audit artifact."""
    job = await service.get(audit_id)
    artifact = next(
        (item for item in job.artifacts if item.artifact_type == artifact_type),
        None,
    )
    if artifact is None:
        raise AuditNotFoundError("audit artifact not found")
    from app.security.artifacts import public_content, public_path
    from app.security.files import SecurityError

    try:
        path = public_path(service.settings, job, artifact)
        content = public_content(service.settings, job, artifact)
    except (SecurityError, OSError):
        raise AuditNotFoundError("audit artifact is not available") from None
    return ApiResponse(
        data=AuditArtifactContentData(
            audit_id=job.id,
            artifact_type=artifact.artifact_type,
            path=str(path),
            content=content,
        )
    )


@router.get("/{audit_id}/report", response_model=ApiResponse[AuditReportData])
async def get_audit_report(
    audit_id: str,
    service: Annotated[AuditService, Depends(get_audit_service)],
) -> ApiResponse[AuditReportData]:
    """Build and return the current structured report for one audit."""
    job = await service.get(audit_id)
    from app.security.artifacts import redactor_for

    report = redactor_for(service.settings).clean(ReportService().build(job))
    return ApiResponse(data=AuditReportData.model_validate(report))


@router.get("/{audit_id}/events")
async def audit_events(
    audit_id: str,
    service: Annotated[AuditService, Depends(get_audit_service)],
):
    import json
    from pathlib import Path

    from app.security.artifacts import redactor_for
    from app.security.files import inside

    job = await service.get(audit_id)
    events = []
    truncated = False
    if job.workspace_path:
        path = inside(
            service.settings.workspace_root,
            Path(job.workspace_path).parent / "execution-events.jsonl",
        )
        if path.is_file():
            # Bounded reading; an unfinished final JSON line can be retried next poll.
            with path.open("rb") as stream:
                if path.stat().st_size > 256000:
                    stream.seek(-256000, 2)
                    stream.readline()
                    truncated = True
                for line in stream:
                    try:
                        events.append(json.loads(line))
                    except (ValueError, UnicodeDecodeError):
                        continue
    return ApiResponse(
        data=redactor_for(service.settings).clean(
            {
                "audit_id": audit_id,
                "events": events[-200:],
                "truncated": truncated or len(events) > 200,
                "status": job.status,
            }
        )
    )
