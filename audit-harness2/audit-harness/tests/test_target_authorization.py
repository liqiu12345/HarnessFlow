"""Per-task owner consent must replace global target setup without becoming an open proxy."""

import json
import socket
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.exceptions import InvalidInputError
from app.db.base import Base
from app.dependencies import build_audit_service
from app.environments.http_execution import execute_existing
from app.environments.security import EnvironmentError, TargetPolicyError, TargetTransport
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.audit import AuditCreateRequest, ProjectConfigInput
from app.schemas.environment import EnvironmentInput
from app.security.files import SecurityError
from app.security.target_authorization import issue_target_authorization, task_target_policy
from app.services.project_service import ProjectService
from tests.test_project_cli import config
from tests.test_project_cli import repo as repo
from tests.test_project_cli import suite as suite
from tests.test_run_flow import FlowClient


def environment(url="http://127.0.0.1:8001"):
    return EnvironmentInput(mode="existing", base_url=url, readiness={"path": "/health"})


async def test_grant_persists_on_task_and_executes_without_global_allowlist(
    repo, suite, tmp_path, monkeypatch
):
    env = environment()
    config(repo, suite)
    path = repo / ".audit-harness/project.json"
    value = json.loads(path.read_text())
    value.pop("startup")
    value["environment"] = env.model_dump(mode="json")
    path.write_text(json.dumps(value))
    original_config = path.read_bytes()
    settings = Settings(
        _env_file=None,
        audit_repo_root=repo.parent,
        workspace_root=tmp_path / "data/jobs",
        local_access_root=tmp_path / "access",
        environment_allowed_targets=[],
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'audit.db'}")
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            project = await ProjectService(db, settings).register(name="repo", repo=str(repo))
            req = AuditCreateRequest(
                repo=str(repo),
                project_id=project.project_id,
                requester_id="cli",
                audit_mode="full",
                source_scope="full",
                llm_policy="disabled",
                confirmed_target=env.base_url,
            )
            job = await build_audit_service(db, settings).create(req, principal="local_cli")
            assert job.summary["target_authorization"]["audit_id"] == job.id
            assert job.summary["target_authorization"]["addresses"] == ["127.0.0.1"]
            assert path.read_bytes() == original_config
            policy = task_target_policy(settings, job, req.environment)
            assert policy == (["http://127.0.0.1:8001"], ["127.0.0.1/32"])
            calls = []

            def handle(request):
                calls.append(str(request.url))
                return httpx.Response(200, json={"status": "ok"})

            original_transport = TargetTransport
            monkeypatch.setattr(
                "app.environments.http_execution.TargetTransport",
                lambda *a, **kw: original_transport(*a, **kw, inner=httpx.MockTransport(handle)),
            )
            result = await execute_existing(
                settings,
                env,
                AcceptanceTestSuite.model_validate(suite),
                {"dirty": True},
                "disabled",
                target_policy=policy,
            )
            assert (
                result["result"]["passed"] == 1 and result["environment"]["preparation"] == "passed"
            )
            assert calls and all(url.startswith(env.base_url) for url in calls)
            # Retries use the persisted job grant, never a newly edited project address.
            value["environment"]["base_url"] = "http://127.0.0.1:9002"
            path.write_text(json.dumps(value))
            assert task_target_policy(settings, job, req.environment) == policy
            with pytest.raises(SecurityError):
                task_target_policy(settings, job, environment("http://127.0.0.1:9002"))
            copied = SimpleNamespace(
                id="another-job",
                project_id=job.project_id,
                summary=job.summary,
                request_json=job.request_json,
            )
            with pytest.raises(SecurityError):
                task_target_policy(settings, copied, env)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("principal", ["local_browser", "internal", None])
async def test_browser_and_untrusted_principal_cannot_issue_grant(principal):
    with pytest.raises(InvalidInputError, match="本地 CLI"):
        await issue_target_authorization(
            environment(), environment().base_url, principal, project_id="p"
        )


async def test_confirmation_must_match_target_and_temporary_cannot_claim_grant():
    with pytest.raises(InvalidInputError, match="不一致"):
        await issue_target_authorization(
            environment(), "http://127.0.0.1:9002", "local_cli", project_id="p"
        )
    with pytest.raises(InvalidInputError, match="已有测试环境"):
        await issue_target_authorization(
            EnvironmentInput(), "http://127.0.0.1:8001", "local_cli", project_id="p"
        )
    with pytest.raises(ValidationError):
        ProjectConfigInput.model_validate({"confirmed_target": "http://127.0.0.1:8001"})


@pytest.mark.parametrize(
    "target",
    [
        "http://169.254.169.254",
        "http://0.0.0.0:8001",
        "http://224.0.0.1:8001",
        "http://127.0.0.1:8001/api/%2e%2e/private",
    ],
)
async def test_unsafe_targets_rejected_before_connection(target):
    with pytest.raises(InvalidInputError):
        await issue_target_authorization(environment(target), target, "local_cli", project_id="p")


async def test_host_port_prefix_and_redirect_are_scoped():
    env = environment("http://127.0.0.1:8001/api")
    grant = await issue_target_authorization(
        env, env.base_url, "local_cli", project_id="p", audit_id="a"
    )
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:9002/other"})

    transport = TargetTransport(
        env.base_url,
        [grant["base_url"]],
        allowed_networks=grant["allowed_networks"],
        inner=httpx.MockTransport(handler),
    )
    for bad in [
        "http://127.0.0.1:9002/api",
        "http://localhost:8001/api",
        "http://127.0.0.1:8001/api-other",
        "http://127.0.0.1:8001/private",
    ]:
        with pytest.raises(EnvironmentError):
            transport.authorize(httpx.URL(bad))
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        assert (await client.get(env.base_url + "/health")).status_code == 302
    assert calls == [env.base_url + "/health"]


async def test_dns_change_cannot_expand_frozen_ip_scope(monkeypatch):
    import asyncio

    loop = asyncio.get_running_loop()
    address = "127.0.0.1"

    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 8001))]

    monkeypatch.setattr(loop, "getaddrinfo", resolve)
    env = environment("http://test.local:8001")
    grant = await issue_target_authorization(
        env, env.base_url, "local_cli", project_id="p", audit_id="a"
    )
    address = "8.8.8.8"
    transport = TargetTransport(
        env.base_url,
        [grant["base_url"]],
        allowed_networks=grant["allowed_networks"],
        inner=httpx.MockTransport(
            lambda request: pytest.fail("must not connect after DNS changes")
        ),
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(TargetPolicyError):
            await client.get(env.base_url + "/health")


def test_missing_task_record_cannot_fall_back_to_global_permission(tmp_path):
    settings = Settings(
        _env_file=None,
        workspace_root=tmp_path / "jobs",
        environment_allowed_targets=["http://127.0.0.1:8001"],
    )
    job = SimpleNamespace(
        id="a",
        project_id="p",
        summary={},
        request_json={"confirmed_target": "http://127.0.0.1:8001"},
    )
    with pytest.raises(SecurityError):
        task_target_policy(settings, job, environment())


def test_cli_confirmation_is_in_final_prompt_and_does_not_enter_project(
    repo, suite, monkeypatch, capsys
):
    from app.cli.main import main

    monkeypatch.setattr(
        "app.cli.project_commands.tool_checks", lambda: {"git": True, "docker": False}
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    config(repo, suite)
    path = repo / ".audit-harness/project.json"
    value = json.loads(path.read_text())
    value.pop("startup")
    value["environment"] = environment().model_dump(mode="json")
    path.write_text(json.dumps(value))
    prompts = []

    def accept(prompt):
        prompts.append(prompt)
        return "1"

    monkeypatch.setattr("builtins.input", accept)
    client = FlowClient(repo, suite)
    assert main(["run", "--repo", str(repo), "--detach"], client) == 0
    assert len(prompts) == 1
    assert client.probes[0][2]["confirmed_target"] == "http://127.0.0.1:8001"
    assert client.payloads[0]["confirmed_target"] == "http://127.0.0.1:8001"
    assert "本次访问授权" in capsys.readouterr().err
    assert "confirmed_target" not in json.loads(path.read_text())


async def test_http_boundary_accepts_owner_confirmation_and_rejects_browser(
    repo, suite, tmp_path, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    from app.api.v1.routes.projects import get_session
    from app.api.v1.routes.projects import router as projects_router
    from app.core.config import get_settings
    from app.projects.onboarding import atomic_json
    from app.security.access import LocalAccess
    from app.security.access_http import LocalAccessMiddleware
    from app.security.access_http import router as access_router

    config(repo, suite)
    data = json.loads((repo / ".audit-harness/project.json").read_text())
    data.pop("startup")
    data["environment"] = environment().model_dump(mode="json")
    atomic_json(repo, ".audit-harness/project.json", data)
    settings = Settings(
        _env_file=None,
        audit_repo_root=repo.parent,
        workspace_root=tmp_path / "data/jobs",
        local_access_root=tmp_path / "access",
        environment_allowed_targets=[],
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'http.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    access = LocalAccess(settings.local_access_root)
    access.initialize()
    app = FastAPI()
    app.state.local_settings = settings
    app.include_router(projects_router, prefix="/api/v1")
    app.include_router(access_router)
    app.add_middleware(LocalAccessMiddleware, settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def session():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_session] = session

    @app.exception_handler(InvalidInputError)
    async def invalid(request, error):
        return JSONResponse({"code": error.code, "msg": str(error)}, status_code=400)

    calls = []

    def handle(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"status": "ok"})

    original = TargetTransport
    monkeypatch.setattr(
        "app.environments.security.TargetTransport",
        lambda *a, **kw: original(*a, **kw, inner=httpx.MockTransport(handle)),
    )
    try:
        async with factory() as db:
            project = await ProjectService(db, settings).register(name="repo", repo=str(repo))
            project_id = project.project_id
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8000",
        ) as client:
            endpoint = f"/api/v1/projects/{project_id}/check"
            payload = {"confirmed_target": "http://127.0.0.1:8001"}
            assert (await client.post(endpoint, json=payload)).status_code == 401
            owner = await client.post(
                endpoint, json=payload, headers={"Authorization": "Bearer " + access.token()}
            )
            assert owner.status_code == 200 and owner.json()["data"]["status"] == "passed"
            assert len(calls) == 1
            session_result = await client.post(
                "/api/v1/local/session",
                json={"bootstrap_token": access.bootstrap()},
                headers={"Origin": "http://127.0.0.1:8000"},
            )
            csrf = session_result.json()["data"]["csrf_token"]
            browser = await client.post(
                endpoint,
                json=payload,
                headers={"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": csrf},
            )
            assert browser.status_code == 400 and "本地 CLI" in browser.json()["msg"]
            assert len(calls) == 1
    finally:
        await engine.dispose()
