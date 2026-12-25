"""Project registration, baseline, disposition, and policy endpoints."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import async_session_factory
from app.schemas.common import ApiResponse
from app.schemas.environment import EnvironmentInput
from app.services.project_service import ProjectService

router = APIRouter(prefix="/projects", tags=["projects"])


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    repo: str = Field(min_length=1)


class ProjectData(BaseModel):
    project_id: str
    name: str
    git_remote: str | None
    root_commits: list[str]
    last_path: str
    baseline_audit_id: str | None
    created_at: datetime


class BaselineRequest(BaseModel):
    audit_id: str = Field(min_length=1, max_length=36)


class DispositionRequest(BaseModel):
    fingerprint: str = Field(min_length=1, max_length=16)
    status: str
    actor: str = Field(min_length=1, max_length=255)
    reason: str | None = None
    expires_at: datetime | None = None


class DispositionData(BaseModel):
    fingerprint: str
    status: str
    reason: str | None
    actor: str
    expires_at: datetime | None
    updated_at: datetime


class PolicyRequest(BaseModel):
    content: dict | None = None


class PolicyData(BaseModel):
    policy_id: str
    project_id: str
    version: int
    content: dict
    created_at: datetime


async def get_session():
    async with async_session_factory() as session:
        yield session


def _project_data(project) -> ProjectData:
    return ProjectData(
        project_id=project.project_id,
        name=project.name,
        git_remote=project.git_remote,
        root_commits=list(project.root_commits or []),
        last_path=project.last_path,
        baseline_audit_id=project.baseline_audit_id,
        created_at=project.created_at,
    )


@router.post("", response_model=ApiResponse[ProjectData])
async def create_project(
    request: ProjectCreateRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApiResponse[ProjectData]:
    project = await ProjectService(session, settings).register(name=request.name, repo=request.repo)
    return ApiResponse(data=_project_data(project))


@router.get("")
async def list_projects(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """Bounded project options under this instance's authorized checkout root."""
    from sqlalchemy import false, func, or_, select

    from app.models.registered_project import RegisteredProject

    root = str(settings.audit_repo_root.resolve()).rstrip("/") if settings.audit_repo_root else None
    allowed = (
        or_(
            RegisteredProject.last_path == root,
            RegisteredProject.last_path.startswith(root + "/", autoescape=True),
        )
        if root
        else false()
    )
    total = await session.scalar(select(func.count()).select_from(RegisteredProject).where(allowed))
    projects = await session.scalars(
        select(RegisteredProject)
        .where(allowed)
        .order_by(RegisteredProject.name, RegisteredProject.project_id)
        .limit(limit)
        .offset(offset)
    )
    return ApiResponse(
        data={
            "total": total or 0,
            "limit": limit,
            "offset": offset,
            "items": [
                {
                    "project_id": p.project_id,
                    "name": p.name,
                    "baseline_audit_id": p.baseline_audit_id,
                }
                for p in projects
            ],
        }
    )


@router.get("/{project_id}", response_model=ApiResponse[ProjectData])
async def get_project(
    project_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApiResponse[ProjectData]:
    project = await ProjectService(session, settings).get(project_id)
    return ApiResponse(data=_project_data(project))


@router.post("/{project_id}/baseline", response_model=ApiResponse[ProjectData])
async def set_baseline(
    project_id: str,
    request: BaselineRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApiResponse[ProjectData]:
    from app.models.audit_job import AuditJob

    audit = await session.get(AuditJob, request.audit_id)
    if audit is None:
        from app.core.exceptions import AuditNotFoundError

        raise AuditNotFoundError("audit job not found")
    project = await ProjectService(session, settings).set_baseline(project_id, audit)
    return ApiResponse(data=_project_data(project))


@router.get("/{project_id}/dispositions", response_model=ApiResponse[list[DispositionData]])
async def list_dispositions(
    project_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApiResponse[list[DispositionData]]:
    rows = await ProjectService(session, settings).list_dispositions(project_id)
    return ApiResponse(
        data=[
            DispositionData(
                fingerprint=row.fingerprint,
                status=row.status,
                reason=row.reason,
                actor=row.actor,
                expires_at=row.expires_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ]
    )


@router.put("/{project_id}/dispositions", response_model=ApiResponse[DispositionData])
async def update_disposition(
    project_id: str,
    request: DispositionRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApiResponse[DispositionData]:
    row = await ProjectService(session, settings).upsert_disposition(
        project_id=project_id,
        fingerprint=request.fingerprint,
        status=request.status,
        actor=request.actor,
        reason=request.reason,
        expires_at=request.expires_at,
    )
    return ApiResponse(
        data=DispositionData(
            fingerprint=row.fingerprint,
            status=row.status,
            reason=row.reason,
            actor=row.actor,
            expires_at=row.expires_at,
            updated_at=row.updated_at,
        )
    )


@router.post("/{project_id}/policy", response_model=ApiResponse[PolicyData])
async def add_policy(
    project_id: str,
    request: PolicyRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ApiResponse[PolicyData]:
    policy = await ProjectService(session, settings).add_policy(project_id, request.content)
    return ApiResponse(
        data=PolicyData(
            policy_id=policy.policy_id,
            project_id=policy.project_id,
            version=policy.version,
            content=policy.content,
            created_at=policy.created_at,
        )
    )


@router.get("/{project_id}/environment")
async def get_environment(
    project_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    project = await ProjectService(session, settings).get(project_id)
    return ApiResponse(
        data={"environment": project.environment_config, "version": project.environment_version}
    )


@router.put("/{project_id}/environment")
async def set_environment(
    project_id: str,
    environment: EnvironmentInput,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    project = await ProjectService(session, settings).set_environment(project_id, environment)
    return ApiResponse(
        data={"environment": project.environment_config, "version": project.environment_version}
    )


class PreparationRequest(BaseModel):
    environment: EnvironmentInput | None = None
    openapi_path: str | None = Field(default=None, max_length=500)
    document: str | None = None
    regenerate: bool = False
    kind: str = "suite"
    config_path: str = ".audit-harness/project.json"
    scope: str = "full"
    branch: str | None = None
    commit: str | None = None
    include_untracked: bool = False
    allow_dirty: bool = False
    confirmed_target: str | None = Field(default=None, min_length=1, max_length=2048)


@router.post("/{project_id}/prepare")
async def prepare_project(
    project_id: str,
    request: PreparationRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    http_request: Request = None,
):
    from pathlib import Path

    from fastapi.responses import JSONResponse

    from app.core.exceptions import LlmError
    from app.services.preparation_service import PreparationService

    project = await ProjectService(session, settings).get(project_id)
    await ProjectService(session, settings).verify_checkout(project_id, project.last_path)
    if request.kind not in {
        "suite",
        "compose",
        "project",
        "suite_from_project",
        "suite_review",
    } or request.scope not in {
        "full",
        "branch",
        "worktree",
        "commit",
    }:
        return JSONResponse(
            status_code=422, content={"code": 10001, "msg": "不支持的准备类型或范围"}
        )
    try:
        openapi = None
        openapi_warning = None
        if request.openapi_path:
            from app.security.target_authorization import issue_target_authorization
            from app.services.openapi_material import OpenApiUnavailable, fetch_openapi

            if not request.environment or not request.confirmed_target:
                raise ValueError("读取服务接口说明需要已有环境及本次访问确认")
            grant = await issue_target_authorization(
                request.environment,
                request.confirmed_target,
                getattr(http_request.state, "local_principal", None) if http_request else None,
                project_id=project_id,
            )
            try:
                openapi = await fetch_openapi(
                    settings, request.environment, request.openapi_path, grant
                )
            except OpenApiUnavailable as exc:
                openapi_warning = str(exc) + "。已改用项目材料查证。"
        result = await PreparationService(settings).generate(
            Path(project.last_path),
            document=request.document,
            regenerate=request.regenerate,
            kind=request.kind,
            config_path=request.config_path,
            scope=request.scope,
            branch=request.branch,
            allow_dirty=request.allow_dirty,
            commit=request.commit,
            include_untracked=request.include_untracked,
            environment=request.environment,
            openapi=openapi,
        )
        import uuid

        from app.security.files import private_directory, write_private

        if openapi_warning:
            result["metadata"]["openapi_warning"] = openapi_warning
        reference = uuid.uuid4().hex
        result["metadata"]["preparation_id"] = reference
        write_private(
            private_directory(settings.workspace_root.parent / "preparations")
            / (reference + ".json"),
            {"project_id": project_id, "metadata": result["metadata"]},
            exclusive=True,
        )
        return ApiResponse(data=result)
    except LlmError as exc:
        upstream = exc.context.get("status_code")
        message = exc.public_message
        if isinstance(upstream, int) and 500 <= upstream <= 599:
            message = (
                f"模型服务暂时不可用（上游 HTTP {upstream}），本次准备未完成，"
                "项目文件未修改。请稍后重新运行 init；不会自动反复重试。"
            )
        return JSONResponse(status_code=exc.http_status, content={"code": exc.code, "msg": message})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"code": 10001, "msg": str(exc)[:1000]})


@router.get("/{project_id}/latest")
async def latest_project_task(
    project_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    from sqlalchemy import select

    from app.models.audit_job import AuditJob

    await ProjectService(session, settings).get(project_id)
    job = await session.scalar(
        select(AuditJob)
        .where(AuditJob.project_id == project_id)
        .order_by(AuditJob.created_at.desc())
        .limit(1)
    )
    return ApiResponse(data={"audit_id": job.id if job else None})


@router.get("/local/status")
async def local_instance_status(settings: Annotated[Settings, Depends(get_settings)]):
    import fcntl
    import os

    active = False
    lock = settings.local_access_root / "worker.lock"
    if lock.is_file():
        fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                active = True
        finally:
            os.close(fd)
    return ApiResponse(
        data={
            "project_cli_protocol": 1,
            "worker_active": active,
            "audit_repo_root": str(settings.audit_repo_root) if settings.audit_repo_root else None,
        }
    )


@router.post("/{project_id}/check")
async def check_project_connection(
    project_id: str,
    request: PreparationRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    http_request: Request = None,
):
    from pathlib import Path

    import httpx

    from app.api_testing.json_assertions import JsonAssertionEngine
    from app.environments.security import (
        EnvironmentError,
        TargetPolicyError,
        TargetTransport,
        credentials,
    )
    from app.projects.onboarding import load_config

    project = await ProjectService(session, settings).get(project_id)
    await ProjectService(session, settings).verify_checkout(project_id, project.last_path)
    config = load_config(Path(project.last_path), request.config_path)
    env = config.environment if config else None
    if not env or env.mode != "existing":
        return ApiResponse(data={"status": "not_checked", "reason": "临时环境检查不会启动业务服务"})
    allowed_targets, allowed_networks = (
        settings.environment_allowed_targets,
        settings.environment_allowed_networks,
    )
    if request.confirmed_target:
        from app.security.target_authorization import issue_target_authorization

        grant = await issue_target_authorization(
            env,
            request.confirmed_target,
            getattr(http_request.state, "local_principal", None) if http_request else None,
            project_id=project_id,
        )
        allowed_targets, allowed_networks = [grant["base_url"]], grant["allowed_networks"]
    try:
        headers = credentials(
            env.auth_refs,
            settings.environment_allowed_credentials,
            root=settings.local_access_root,
            target=env.base_url,
        )
        transport = TargetTransport(
            env.base_url,
            allowed_targets,
            headers=headers,
            allowed_networks=allowed_networks,
        )
        async with httpx.AsyncClient(
            base_url=env.base_url,
            transport=transport,
            timeout=3,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = await client.get(env.readiness.path)
            matched = response.status_code == env.readiness.expected_status
            if matched and env.readiness.assertions:
                matched = all(
                    JsonAssertionEngine().matches(response.json(), a)
                    for a in env.readiness.assertions
                )
        return ApiResponse(
            data={
                "status": "passed" if matched else "failed",
                "status_code": response.status_code,
                "reason": "测试凭证无效、已过期或权限不足，请更新凭证"
                if response.status_code in {401, 403}
                else None,
                "deployment_verified": False,
            }
        )
    except TargetPolicyError:
        return ApiResponse(
            data={
                "status": "failed",
                "reason": (
                    "测试地址超出本次确认范围，或地址解析结果已变化；请核对地址后重新确认。"
                    if request.confirmed_target
                    else "测试地址或网络尚未获准访问；请在工具实例配置中核对 "
                    "ENVIRONMENT_ALLOWED_TARGETS 和 ENVIRONMENT_ALLOWED_NETWORKS，"
                    "并重启本地审计服务。"
                ),
            }
        )
    except (httpx.HTTPError, ValueError, EnvironmentError):
        return ApiResponse(
            data={"status": "failed", "reason": "目标不可达、未授权或就绪条件不满足"}
        )
