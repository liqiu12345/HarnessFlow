import fcntl
import hashlib
import json
import socket
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.environments.compose import ComposePolicy, inside
from app.environments.http_execution import execute_http
from app.environments.security import (
    EnvironmentError,
    Redactor,
    TargetPolicyError,
    TargetTransport,
    credentials,
)
from app.quality.project_gate import evaluate_project_gate
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.environment import EnvironmentInput


def existing(**kwargs):
    return EnvironmentInput.model_validate(
        {
            "mode": "existing",
            "base_url": "http://127.0.0.1:8000/api",
            "readiness": {"path": "health", "timeout_seconds": 0.05},
            **kwargs,
        }
    )


def suite(method="GET"):
    return AcceptanceTestSuite.model_validate(
        {
            "id": "test",
            "tests": [
                {
                    "id": "health",
                    "name": "health",
                    "method": method,
                    "path": "/health",
                    "expected_status": 200,
                    "category": "happy_path",
                    "assertions": [{"path": "ok", "operator": "equals", "expected": True}],
                }
            ],
        }
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "existing"},
        {"mode": "existing", "base_url": "file:///tmp/x", "readiness": {}},
        {"mode": "existing", "base_url": "http://user:password@localhost", "readiness": {}},
        {"mode": "temporary", "provider": "compose", "readiness": {}},
        {"mode": "temporary", "base_url": "http://localhost"},
        {
            "mode": "existing",
            "base_url": "http://localhost",
            "readiness": {},
            "provider": "compose",
        },
    ],
)
def test_environment_rejects_ambiguous_configuration(payload):
    with pytest.raises(ValidationError):
        EnvironmentInput.model_validate(payload)


def test_credentials_are_allowlisted_and_redacted(monkeypatch):
    monkeypatch.setenv("AUDIT_TEST_TOKEN", "unique-test-token")
    with pytest.raises(EnvironmentError):
        credentials({"X-Token": "AUDIT_TEST_TOKEN"}, [])
    values = credentials({"X-Token": "AUDIT_TEST_TOKEN"}, ["AUDIT_TEST_TOKEN"])
    assert values["X-Token"] == "unique-test-token"
    assert "unique-test-token" not in json.dumps(
        Redactor(values.values()).clean({"result": ["echo unique-test-token"]})
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://other:8000/api/health",
        "http://127.0.0.1:8001/api",
        "http://127.0.0.1:8000/private",
        "http://127.0.0.1:8000/api/%2e%2e/private",
        "http://127.0.0.1:8000/api/%252e%252e/private",
    ],
)
def test_target_policy_covers_final_url(url):
    transport = TargetTransport("http://127.0.0.1:8000/api", ["http://127.0.0.1:8000/api"])
    with pytest.raises(EnvironmentError):
        transport.authorize(httpx.URL(url))


@pytest.mark.asyncio
async def test_transport_pins_resolution_and_overrides_auth(monkeypatch):
    seen = []

    async def reply(request):
        seen.append((str(request.url), request.headers["host"], request.headers["X-Token"]))
        return httpx.Response(200, json={"ok": True})

    transport = TargetTransport(
        "http://localhost:8000/api",
        ["http://localhost:8000/api"],
        headers={"X-Token": "secret"},
        inner=httpx.MockTransport(reply),
        allowed_networks=["127.0.0.0/8"],
    )
    loop = __import__("asyncio").get_running_loop()
    monkeypatch.setattr(
        loop,
        "getaddrinfo",
        AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8000))]),
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.get(
            "http://localhost:8000/api/health", headers={"X-Token": "override"}
        )
    assert response.status_code == 200
    assert seen == [("http://127.0.0.1:8000/api/health", "localhost:8000", "secret")]


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["169.254.169.254", "10.0.0.2", "::ffff:169.254.169.254", "::"])
async def test_rebinding_or_metadata_addresses_are_rejected(monkeypatch, address):
    loop = __import__("asyncio").get_running_loop()
    monkeypatch.setattr(
        loop,
        "getaddrinfo",
        AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]),
    )
    transport = TargetTransport(
        "http://test.local/api", ["http://test.local/api"], allowed_networks=["127.0.0.0/8"]
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(TargetPolicyError):
            await client.get("http://test.local/api/health")


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 401, 500, 302])
async def test_readiness_is_not_just_tcp_connect(monkeypatch, status, tmp_path):
    from app.environments import http_execution

    requests = []

    def make_transport(*args, **kwargs):
        class Mock(httpx.MockTransport):
            origin = staticmethod(TargetTransport.origin)

            def authorize(self, url):
                pass

        async def reply(request):
            requests.append(request)
            return httpx.Response(
                status, json={"ok": True}, headers={"Location": "http://forbidden/"}
            )

        return Mock(reply)

    monkeypatch.setattr(http_execution, "TargetTransport", make_transport)
    output = await execute_http(
        existing(),
        suite(),
        allowed_targets=["http://127.0.0.1:8000/api"],
        headers={},
        lock_root=tmp_path,
    )
    assert output["environment"]["api_executed"] == (status == 200)
    if status != 200:
        assert output["result"] is None
    assert all(request.url.host == "127.0.0.1" for request in requests)


@pytest.mark.asyncio
async def test_write_tests_require_data_contract():
    output = await execute_http(
        existing(), suite("POST"), allowed_targets=["http://127.0.0.1:8000/api"], headers={}
    )
    assert not output["environment"]["api_executed"]
    assert "dedicated" in output["environment"]["error"]


@pytest.mark.asyncio
async def test_target_is_exclusively_locked(tmp_path):
    env = existing()
    key = hashlib.sha256(str(TargetTransport.origin(httpx.URL(env.base_url))).encode()).hexdigest()
    with (tmp_path / key).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        output = await execute_http(
            env, suite(), allowed_targets=[env.base_url], headers={}, lock_root=tmp_path
        )
    assert output["environment"]["error"] == "target environment is in use"


def compose():
    return {"services": {"api": {"image": "audit-harness/python-basic:3.11"}}}


@pytest.mark.parametrize(
    "field,value",
    [
        ("privileged", True),
        ("network_mode", "host"),
        ("pid", "host"),
        ("devices", ["/dev/null"]),
        ("ports", ["8000:8000"]),
        ("container_name", "shared"),
        ("env_file", ["/etc/passwd"]),
        ("extra_hosts", ["host:host-gateway"]),
        ("cap_add", ["SYS_ADMIN"]),
        ("deploy", {}),
        ("volumes", ["/var/run/docker.sock:/var/run/docker.sock"]),
        ("image", "unapproved:latest"),
    ],
)
def test_compose_rejects_unsafe_or_unsupported_fields(tmp_path, field, value):
    config = compose()
    config["services"]["api"][field] = value
    with pytest.raises(EnvironmentError):
        ComposePolicy(Settings(_env_file=None), tmp_path, "audit-test").validate(config)


@pytest.mark.parametrize(
    "resource,content",
    [
        ("volumes", {"data": {"external": True}}),
        ("volumes", {"data": {"name": "shared"}}),
        ("networks", {"default": {"external": True}}),
        ("networks", {"other": {}}),
        ("include", ["/tmp/x"]),
        ("secrets", {"password": {"file": "/etc/passwd"}}),
    ],
)
def test_compose_rejects_shared_resources(tmp_path, resource, content):
    config = compose()
    config[resource] = content
    with pytest.raises(EnvironmentError):
        ComposePolicy(Settings(_env_file=None), tmp_path, "audit-test").validate(config)


def test_compose_enforces_limits_and_labels(tmp_path):
    config = compose()
    config["services"]["api"]["mem_limit"] = "100g"
    config["services"]["api"]["cpus"] = 100
    result = ComposePolicy(Settings(_env_file=None), tmp_path, "audit-test").validate(config)
    assert result["services"]["api"]["mem_limit"] == "1g"
    assert result["services"]["api"]["cpus"] == 1
    assert result["networks"]["default"]["internal"] is True
    assert result["services"]["api"]["labels"]["audit-harness.environment"] == "audit-test"


def test_symlink_cannot_escape_context(tmp_path):
    (tmp_path / "escape").symlink_to("/etc")
    with pytest.raises(EnvironmentError):
        inside(tmp_path, "escape/passwd")


@pytest.mark.parametrize(
    "environment,expected",
    [
        (
            {"mode": "existing", "preparation": "passed", "deployment": {"status": "unknown"}},
            "inconclusive",
        ),
        (
            {"mode": "temporary", "provider": "compose", "deployment": {"status": "unknown"}},
            "inconclusive",
        ),
        (
            {
                "mode": "temporary",
                "provider": "compose",
                "deployment": {"status": "built_from_snapshot"},
            },
            "pass",
        ),
        ({"mode": "temporary", "cleanup": {"status": "failed"}}, "fail"),
    ],
)
def test_gate_respects_environment_evidence(environment, expected):
    result = evaluate_project_gate(
        audit_id="a",
        policy={"version": 1},
        comparison={"baseline_audit_id": "b", "comparable": True},
        dispositions=[],
        api_results=[{"passed": True, "name": "health"}],
        api_executed=True,
        scan_status="success",
        evidence_path="result.json",
        environment=environment,
    )
    assert result["status"] == expected


@pytest.mark.asyncio
async def test_cleanup_runs_after_business_failure_using_extracted_ids(monkeypatch):
    from app.environments import http_execution

    requests = []

    def make_transport(*args, **kwargs):
        class Mock(httpx.MockTransport):
            def authorize(self, url):
                pass

        async def reply(request):
            requests.append((request.method, request.url.path))
            if request.method == "POST":
                return httpx.Response(200, json={"id": "created-123"})
            if request.method == "DELETE":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(200, json={"ok": True})

        return Mock(reply)

    monkeypatch.setattr(http_execution, "TargetTransport", make_transport)
    tests = [
        {
            "id": "create",
            "name": "create",
            "method": "POST",
            "path": "/items",
            "category": "chain",
            "expected_status": 200,
            "extract": {"id": "id"},
        },
        {
            "id": "read",
            "name": "read",
            "method": "GET",
            "path": "/items/{{create.id}}",
            "depends_on": ["create"],
            "category": "chain",
            "expected_status": 200,
            "assertions": [{"path": "ok", "operator": "equals", "expected": False}],
        },
        {
            "id": "delete",
            "name": "delete",
            "method": "DELETE",
            "path": "/items/{{create.id}}",
            "depends_on": ["read"],
            "category": "chain",
            "expected_status": 200,
        },
    ]
    env = existing(
        data={
            "access": "dedicated",
            "namespace": "test",
            "cleanup": "suite",
            "cleanup_test_ids": ["delete"],
            "reason": "test",
        }
    )
    out = await execute_http(
        env,
        AcceptanceTestSuite(id="chain", tests=tests),
        allowed_targets=[env.base_url],
        headers={},
    )
    assert out["result"]["failed"] == 1
    assert out["environment"]["cleanup"]["status"] == "passed"
    assert requests[-1] == ("DELETE", "/api/items/created-123")


def test_inline_compose_secrets_require_references():
    with pytest.raises(ValidationError):
        EnvironmentInput.model_validate(
            {
                "provider": "compose",
                "readiness": {},
                "compose": {
                    "target_service": "api",
                    "port": 8000,
                    "content": {
                        "services": {
                            "api": {
                                "image": "postgres:16-alpine",
                                "environment": {"POSTGRES_PASSWORD": "secret"},
                            }
                        }
                    },
                },
            }
        )


@pytest.mark.asyncio
async def test_project_defaults_request_override_and_persisted_snapshot(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from test_project_registry import make_repo

    from app.db.base import Base
    from app.dependencies import build_audit_service
    from app.schemas.audit import AuditCreateRequest
    from app.services.project_service import ProjectService

    repo = tmp_path / "repo"
    make_repo(repo)
    config = repo / ".audit-harness"
    config.mkdir()
    (config / "project.json").write_text(
        json.dumps(
            {
                "environment": existing(base_url="http://127.0.0.1:7000").model_dump(mode="json"),
                "startup": {"command": "python app.py", "port": 7000},
            }
        )
    )
    settings = Settings(_env_file=None, audit_repo_root=tmp_path, workspace_root=tmp_path / "tasks")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        projects = ProjectService(session, settings)
        project = await projects.register(name="env-project", repo=str(repo))
        service = build_audit_service(session, settings)
        base = {
            "project_id": project.project_id,
            "requester_id": "test",
            "repo": str(repo),
            "audit_mode": "full",
            "llm_policy": "disabled",
            "api_document_markdown": "GET /health",
        }
        repo_request = AuditCreateRequest.model_validate(base)
        await service.create(repo_request)
        assert repo_request.environment_source == "repository"
        await projects.set_environment(
            project.project_id, existing(base_url="http://127.0.0.1:8000")
        )
        project_request = AuditCreateRequest.model_validate(base)
        job = await service.create(project_request)
        assert project_request.environment_source == "project"
        assert project_request.environment.base_url == "http://127.0.0.1:8000"
        # Repository startup is inherited, not an explicitly conflicting request field.
        assert project_request.startup_command == "python app.py"
        await projects.set_environment(
            project.project_id, existing(base_url="http://127.0.0.1:9000")
        )
        payload = json.loads((settings.workspace_root / job.id / "audit_request.json").read_text())
        assert payload["environment"]["base_url"] == "http://127.0.0.1:8000"
        assert payload["environment_version"] == 1
        request = AuditCreateRequest.model_validate(
            {
                **base,
                "environment": existing(base_url="http://127.0.0.1:6000", auth_refs={}).model_dump(
                    mode="json"
                ),
            }
        )
        await service.create(request)
        assert request.environment_source == "request"
        assert request.environment.base_url == "http://127.0.0.1:6000"
        assert not request.environment.auth_refs
    await engine.dispose()


@pytest.mark.asyncio
async def test_compose_cleanup_reports_failures_and_keeps_original_error(tmp_path, monkeypatch):
    from app.environments import compose as module

    class Resource:
        id = "owned-resource"

        def remove(self, **kwargs):
            raise RuntimeError("cleanup failed")

    class Manager:
        def list(self, **kwargs):
            return [Resource()]

    class Client:
        containers = Manager()
        networks = Manager()
        volumes = Manager()

        class images:
            @staticmethod
            def list():
                return []

        def version(self):
            return {"Version": "test"}

        def close(self):
            pass

    async def command(args, *unused):
        if "version" in args:
            return "2.0"
        if "config" in args:
            return json.dumps(compose())
        raise EnvironmentError("original startup failure")

    monkeypatch.setattr(module, "command", command)
    monkeypatch.setattr(module.docker, "from_env", lambda: Client())
    env = EnvironmentInput.model_validate(
        {
            "provider": "compose",
            "readiness": {},
            "compose": {"target_service": "api", "port": 8000, "content": compose()},
        }
    )
    workspace = tmp_path / "repo"
    workspace.mkdir()
    inputs = tmp_path / "input"
    inputs.mkdir()
    out = await module.ComposeEnvironment(Settings(_env_file=None)).execute(
        environment=env,
        suite=suite(),
        workspace=workspace,
        audit_input=inputs,
        audit_id="test",
        snapshot={},
        llm_policy="disabled",
    )
    assert out["environment"]["error"] == "original startup failure"
    assert out["environment"]["cleanup"]["status"] == "failed"
    assert out["environment"]["cleanup"]["errors"]
    assert {p.name for p in inputs.iterdir()} == {"environment-resources.json"}


@pytest.mark.asyncio
async def test_known_api_failure_is_fail_even_when_external_version_is_unknown():
    result = evaluate_project_gate(
        audit_id="a",
        policy={},
        comparison=None,
        dispositions=[],
        api_results=[{"passed": False}],
        api_executed=True,
        scan_status="success",
        evidence_path="x",
        environment={"mode": "existing", "deployment": {"status": "unknown"}},
    )
    assert result["status"] == "fail"


@pytest.mark.asyncio
async def test_fixed_tcp_gateway_rejects_rebinding(monkeypatch):
    import asyncio
    import ipaddress

    from app.environments.tcp_gateway import allowed_address

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop,
        "getaddrinfo",
        AsyncMock(
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 9000))]
        ),
    )
    with pytest.raises(ValueError):
        await allowed_address("authorized.test", 9000, [ipaddress.ip_network("0.0.0.0/0")])


@pytest.mark.parametrize(
    "instruction",
    [
        "FROM unapproved/image:latest",
        "FROM ${IMAGE}",
        "FROM audit-harness/python-basic:3.11\nCOPY --from=unapproved/image /data /data",
        "FROM audit-harness/python-basic:3.11\nADD https://example.com/file /data",
        "# syntax=custom/frontend\nFROM audit-harness/python-basic:3.11",
    ],
)
def test_compose_build_source_policy(tmp_path, instruction):
    (tmp_path / "Dockerfile").write_text(instruction + "\n")
    config = {"services": {"api": {"build": "."}}}
    with pytest.raises(EnvironmentError):
        ComposePolicy(Settings(_env_file=None), tmp_path, "audit-test").validate(config)


@pytest.mark.parametrize("legacy", [False, True])
def test_database_migration_preserves_existing_project_defaults(tmp_path, legacy):
    import os
    import sqlite3
    import subprocess
    import sys

    database = tmp_path / "migration.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{database}"}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=env,
        check=True,
        capture_output=True,
    )
    with sqlite3.connect(database) as connection:
        if legacy:
            connection.execute("ALTER TABLE projects DROP COLUMN environment_config")
            connection.execute("ALTER TABLE projects DROP COLUMN environment_version")
            connection.execute("UPDATE alembic_version SET version_num='20260713_0003'")
            connection.execute(
                "INSERT INTO projects(project_id,name,git_remote,root_commits,"
                "last_path,created_at) "
                "VALUES ('project','existing',NULL,'[]','/tmp/repo','2026-11-06')"
            )
    if legacy:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=env,
            check=True,
            capture_output=True,
        )
    with sqlite3.connect(database) as connection:
        columns = {x[1] for x in connection.execute("PRAGMA table_info(projects)")}
        audit_columns = {x[1] for x in connection.execute("PRAGMA table_info(audit_jobs)")}
        assert {"environment_config", "environment_version"} <= columns
        assert "project_id" in audit_columns
        if legacy:
            assert connection.execute(
                "SELECT name,environment_version FROM projects"
            ).fetchone() == ("existing", 0)


@pytest.mark.asyncio
async def test_timeout_keeps_extracted_ids_for_final_cleanup(monkeypatch):
    import asyncio

    from app.environments import http_execution

    seen = []

    def transport(*args, **kwargs):
        class Mock(httpx.MockTransport):
            def authorize(self, url):
                pass

        async def reply(request):
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/slow"):
                await asyncio.sleep(1)
            return httpx.Response(200, json={"id": "task-owned", "ok": True})

        return Mock(reply)

    monkeypatch.setattr(http_execution, "TargetTransport", transport)
    tests = [
        {
            "id": "create",
            "name": "create",
            "method": "POST",
            "path": "/items",
            "category": "chain",
            "expected_status": 200,
            "extract": {"id": "id"},
        },
        {
            "id": "slow",
            "name": "slow",
            "method": "GET",
            "path": "/slow",
            "depends_on": ["create"],
            "category": "chain",
            "expected_status": 200,
        },
        {
            "id": "delete",
            "name": "delete",
            "method": "DELETE",
            "path": "/items/{{create.id}}",
            "depends_on": ["slow"],
            "category": "chain",
            "expected_status": 200,
        },
    ]
    env = existing(
        data={
            "access": "dedicated",
            "namespace": "test",
            "cleanup": "suite",
            "cleanup_test_ids": ["delete"],
            "reason": "timeout cleanup",
        }
    )
    out = await execute_http(
        env,
        AcceptanceTestSuite(id="timeout", tests=tests),
        allowed_targets=[env.base_url],
        headers={},
        timeout_seconds=0.15,
    )
    assert out["environment"]["timed_out"] is True
    assert out["environment"]["cleanup"]["status"] == "passed"
    assert out["result"]["failed"] == 1
    assert seen[-1] == ("DELETE", "/api/items/task-owned")


@pytest.mark.asyncio
async def test_response_and_http_logs_do_not_leak_runtime_credentials(monkeypatch, caplog):
    import logging

    from app.environments import http_execution

    secret = "topic6-unique-runtime-secret"

    def transport(*args, **kwargs):
        class Mock(httpx.MockTransport):
            def authorize(self, url):
                pass

        return Mock(lambda request: httpx.Response(200, json={"ok": True, "echo": secret}))

    monkeypatch.setattr(http_execution, "TargetTransport", transport)
    case = suite()
    case.tests[0].path = "/health?echo=" + secret
    with caplog.at_level(logging.INFO, logger="httpx"):
        out = await execute_http(
            existing(),
            case,
            allowed_targets=["http://127.0.0.1:8000/api"],
            headers={"X-Token": secret},
        )
    assert secret not in json.dumps(out)
    assert secret not in caplog.text
    assert "[REDACTED]" in json.dumps(out)


@pytest.mark.asyncio
async def test_workspace_rejects_external_symlinks_before_preparation(tmp_path):
    from test_project_registry import make_repo

    from app.services.workspace_service import WorkspaceService

    repo = tmp_path / "repo"
    make_repo(repo)
    external = tmp_path / "outside.yml"
    external.write_text("services: {}")
    (repo / "compose.yml").symlink_to(external)
    from app.core.exceptions import InvalidInputError

    with pytest.raises(InvalidInputError, match="symbolic link escapes"):
        await WorkspaceService(
            Settings(_env_file=None, audit_repo_root=tmp_path, workspace_root=tmp_path / "tasks")
        ).prepare(
            audit_id="symlink", repo=str(repo), audit_mode="full", base_commit=None, patch=None
        )
    assert not (tmp_path / "tasks/symlink/workspace").exists()


def test_source_snapshot_includes_untracked_audit_configuration(tmp_path):
    from test_project_registry import make_repo

    from app.environments.execution import code_snapshot

    repo = tmp_path / "repo"
    make_repo(repo)
    assert code_snapshot(repo)["dirty"] is False
    (repo / ".audit-acceptance-result.json").write_text("{}")
    assert code_snapshot(repo)["dirty"] is False
    config = repo / ".audit-harness"
    config.mkdir()
    (config / "run_backend.py").write_text('print("untracked startup")')
    assert code_snapshot(repo)["dirty"] is True


def test_frozen_compose_preserves_resolved_password_and_sql_dollars(tmp_path):
    import os
    import shutil
    import subprocess

    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is required for configuration roundtrip")
    normalized = {
        "services": {
            "api": {
                "image": "python:3.11",
                "command": ["psql", "-c", "DO $$$$ BEGIN SELECT 1; END $$$$;"],
                "environment": {"PASSWORD": "resolved-$$LITERAL-$$$$-password"},
            }
        }
    }
    envfile = tmp_path / "empty.env"
    envfile.write_text("")
    completed = subprocess.run(
        [
            "docker",
            "compose",
            "--project-name",
            "roundtrip-test",
            "--env-file",
            str(envfile),
            "-f",
            "-",
            "config",
            "--format",
            "json",
        ],
        input=json.dumps(normalized),
        cwd=tmp_path,
        env={**os.environ, "LITERAL": "must-not-be-substituted"},
        capture_output=True,
        text=True,
        check=True,
    )
    restored = json.loads(completed.stdout)["services"]["api"]
    assert restored["command"] == normalized["services"]["api"]["command"]
    assert restored["environment"] == normalized["services"]["api"]["environment"]
