"""First-use protocol, credential boundaries and real local HTTP dependency execution."""

import copy
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.analysis.discovery import DiscoveryWorkspace, capture_repository, discover
from app.cli.project_commands import _configure_auth
from app.core.config import Settings
from app.environments.http_execution import execute_existing
from app.environments.security import EnvironmentError, credentials
from app.schemas.environment import EnvironmentInput
from app.security.artifacts import redactor_for
from app.security.credentials import resolve, store
from app.services.preparation_service import PreparationService
from app.services.repository_acceptance_service import AcceptanceDraft

ROUTE = "services/web/transport/http/v1/endpoints/catalogue.py"


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for n in range(35):
        path = repo / f"scripts/{n:02}.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text("# unrelated setup\n")
    route = repo / ROUTE
    route.parent.mkdir(parents=True)
    route.write_text(
        "# "
        + "long declaration " * 500
        + '\n@router.get("/records")\ndef records(): return {"data": {"nodes": []}}\n'
    )
    (repo / "README.md").write_text("Application with read-only catalogue endpoints")
    (repo / ".env").write_text("SECRET=do-not-read")
    for args in (
        ["init", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=T", "-c", "user.email=t@x", "commit", "-m", "fixture"],
    ):
        subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)
    return repo


def draft(*, auth="none", pending=False):
    rows = [
        {
            "name": "记录列表",
            "method": "GET",
            "path": "/records",
            "expected_json": {"data": {"nodes": []}},
        },
        {
            "name": "记录详情",
            "method": "GET",
            "path": "/records/{record_key}",
            "expected_json": {"key": "example"},
        },
    ]
    return {
        "api_schema": {"endpoints": rows},
        "catalog": [
            {
                "method": "GET",
                "path": row["path"],
                "authentication": auth,
                "status": "needs_credentials" if pending else "executable",
                "evidence": [ROUTE],
            }
            for row in rows
        ],
        "evidence": {"GET " + row["path"]: [ROUTE] for row in rows},
        "explanation": "从路由和返回值整理只读列表与详情。",
        "coverage_notes": ["只读查询，不验证创建与登录机制。"],
        "read_bindings": [
            {
                "source": "GET /records",
                "target": "GET /records/{record_key}",
                "variable": "lookup",
                "json_path": "data.nodes[0].key",
                "target_field": "path",
                "template": "/records/{{lookup}}",
            }
        ],
    }


class ToolProvider:
    def __init__(self, value):
        self.value = value
        self.calls = []

    async def discover(self, transcript, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not transcript:
            return {
                "tool_calls": [
                    {
                        "id": "route",
                        "name": "read_source",
                        "arguments": {"path": ROUTE, "start": 2, "end": 3},
                    }
                ]
            }
        return {"final": copy.deepcopy(self.value)}


def settings_for(tmp_path):
    return Settings(
        _env_file=None,
        workspace_root=tmp_path / "state/jobs",
        local_access_root=tmp_path / "access",
    )


@pytest.mark.asyncio
async def test_deep_route_after_many_scripts_and_large_file_is_readable(project, tmp_path):
    settings = settings_for(tmp_path)
    raw = capture_repository(project, settings)
    assert ROUTE in raw["files"] and len(raw["files"][ROUTE]) > 6000
    assert ".env" not in raw["files"]
    provider = ToolProvider(draft())
    result = await PreparationService(settings, provider).generate(
        project, kind="suite_from_project"
    )
    assert len(result["suite"]["tests"]) == 2
    assert result["metadata"]["files"] == [ROUTE]
    assert result["metadata"]["trace"][0]["arguments"]["start"] == 2
    assert result["metadata"]["coverage_notes"]
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_credentials_complete_pending_catalog_without_repeating_analysis(project, tmp_path):
    settings = settings_for(tmp_path)
    provider = ToolProvider(draft(auth="Bearer", pending=True))
    service = PreparationService(settings, provider)
    environment = EnvironmentInput(
        mode="existing", base_url="http://127.0.0.1:9898", readiness={"path": "/ready"}
    )
    first = await service.generate(project, kind="suite_from_project", environment=environment)
    assert first["status"] == "needs_input" and first["suite"] is None
    assert len(first["catalog"]) == 2 and Path(first["record_path"]).is_file()
    ref = store(
        settings.local_access_root,
        environment.base_url,
        "Authorization",
        "Bearer private-test-value",
    )
    environment.auth_refs = {"Authorization": ref}
    second = await service.generate(project, kind="suite_from_project", environment=environment)
    assert second["status"] == "ready" and len(second["suite"]["tests"]) == 2
    assert second["metadata"]["analysis_cache_hit"]
    assert len(provider.calls) == 2
    assert "private-test-value" not in json.dumps([provider.calls, second])
    assert not (project / ".audit-harness").exists()


@pytest.mark.asyncio
async def test_unread_citation_cannot_become_a_test(project, tmp_path):
    value = draft()
    value["evidence"] = {key: ["scripts/00.py"] for key in value["evidence"]}
    value["catalog"] = []
    with pytest.raises(ValueError, match="已读文件依据"):
        await PreparationService(settings_for(tmp_path), ToolProvider(value)).generate(
            project, kind="suite_from_project"
        )


def test_tool_scope_pagination_and_budget(project, tmp_path):
    raw = capture_repository(project, settings_for(tmp_path))
    workspace = DiscoveryWorkspace(project, raw["files"])
    assert workspace.execute("list_materials", {"prefix": "services/"})["files"] == [ROUTE]
    assert (
        workspace.execute("search_code", {"query": "@router", "prefix": "services/"})["hits"][0][
            "path"
        ]
        == ROUTE
    )
    assert "error" in workspace.execute("read_source", {"path": ".env"})
    assert "error" in workspace.execute("read_source", {"path": "../escape.py"})
    assert "error" in workspace.execute("shell", {"command": "pwd"})
    assert "error" in workspace.execute("read_source", {"path": ROUTE, "start": 1, "end": 999})
    for _ in range(12):
        last = workspace.execute("list_materials", {})
    assert "budget" in last["error"]


@pytest.mark.asyncio
async def test_loop_forces_final_and_stops_within_budget(project, tmp_path):
    class Endless:
        calls = 0

        async def discover(self, transcript, **kwargs):
            self.calls += 1
            return {
                "tool_calls": [{"id": str(self.calls), "name": "list_materials", "arguments": {}}]
            }

    provider = Endless()
    settings = settings_for(tmp_path)
    with pytest.raises(ValueError, match="预算"):
        await discover(
            project,
            settings,
            provider,
            capture_repository(project, settings),
            "data only",
            AcceptanceDraft.model_json_schema(),
        )
    assert provider.calls == 4


@pytest.mark.parametrize(
    "header,value",
    [
        ("Authorization", "Bearer synthetic-key"),
        ("X-Custom-Key", "synthetic-key"),
        ("Cookie", "session=synthetic-key"),
    ],
)
def test_private_credentials_are_target_bound_and_redacted(tmp_path, header, value):
    settings = settings_for(tmp_path)
    target = "http://127.0.0.1:9012"
    ref = store(settings.local_access_root, target, header, value)
    assert resolve(settings.local_access_root, ref, target, header) == value
    assert (
        credentials({header: ref}, [], root=settings.local_access_root, target=target)[header]
        == value
    )
    assert redactor_for(settings).clean(value) == "[REDACTED]"
    assert (
        settings.local_access_root / "http-credentials" / (ref[6:] + ".json")
    ).stat().st_mode & 0o077 == 0
    with pytest.raises(EnvironmentError):
        credentials(
            {header: ref}, [], root=settings.local_access_root, target="http://127.0.0.1:9013"
        )
    with pytest.raises(ValueError):
        resolve(settings.local_access_root, ref, target, "X-Other")


def test_cli_imports_secret_without_putting_value_in_config(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_TEST_TOKEN", "Bearer secret-import")
    args = SimpleNamespace(
        auth_env=["Authorization=DEMO_TEST_TOKEN"], auth_ref=[], clear_auth=False
    )
    value = {"environment": {"mode": "existing", "base_url": "http://127.0.0.1:9123"}}
    _configure_auth(
        args,
        SimpleNamespace(enabled=False),
        value,
        SimpleNamespace(access_root=tmp_path / "access"),
    )
    assert "secret-import" not in json.dumps(value)
    assert value["environment"]["auth_refs"]["Authorization"].startswith("local:")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header,secret",
    [
        ("Authorization", "Bearer example-test-token"),
        ("X-API-Key", "example-test-key"),
        ("Cookie", "session=example-test-cookie"),
    ],
)
@pytest.mark.parametrize("empty", [False, True])
async def test_generated_suite_executes_with_auth_and_runtime_ids(
    project, tmp_path, header, secret, empty
):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            if self.headers.get(header) != secret:
                self.send_response(401)
                self.end_headers()
                return
            body = (
                {"status": "ok"}
                if self.path == "/ready"
                else (
                    {"data": {"nodes": [] if empty else [{"key": "runtime-key"}]}}
                    if self.path == "/records"
                    else {"key": "runtime-key"}
                )
            )
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        settings = settings_for(tmp_path)
        target = f"http://127.0.0.1:{server.server_port}"
        ref = store(settings.local_access_root, target, header, secret)
        env = EnvironmentInput(
            mode="existing", base_url=target, readiness={"path": "/ready"}, auth_refs={header: ref}
        )
        result = await PreparationService(settings, ToolProvider(draft(auth=header))).generate(
            project, kind="suite_from_project", environment=env
        )
        from app.api_testing.suite_validator import validate_suite

        output = await execute_existing(
            settings,
            env,
            validate_suite(result["suite"]),
            {},
            "disabled",
            target_policy=([target], ["127.0.0.1/32"]),
        )
        assert output["result"]["failed"] == 0
        assert output["result"]["passed"] == (1 if empty else 2)
        assert output["result"]["skipped"] == (1 if empty else 0)
        assert ("/records/runtime-key" in requests) is not empty
        assert secret not in json.dumps(output)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert not thread.is_alive()


@pytest.mark.asyncio
async def test_openapi_is_same_target_only_and_no_redirect(tmp_path, monkeypatch):
    from app.services.openapi_material import fetch_openapi

    settings = settings_for(tmp_path)
    target = "http://127.0.0.1:9123"
    env = EnvironmentInput(mode="existing", base_url=target, readiness={"path": "/ready"})
    seen = []

    def respond(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://other.test/openapi.json"})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond))
    grant = {"base_url": target, "allowed_networks": ["127.0.0.1/32"]}
    with pytest.raises(ValueError, match="HTTP 302"):
        await fetch_openapi(settings, env, "/openapi.json", grant)
    assert len(seen) == 1
    with pytest.raises(ValueError):
        await fetch_openapi(settings, env, "//other.test/openapi.json", grant)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_expired_credentials_stop_at_readiness_not_business_defect(
    tmp_path, monkeypatch, status
):
    from app.api_testing.suite_validator import validate_suite

    settings = settings_for(tmp_path)
    target = "http://127.0.0.1:9123"
    ref = store(settings.local_access_root, target, "Authorization", "Bearer expired-test-token")
    env = EnvironmentInput(
        mode="existing",
        base_url=target,
        readiness={"path": "/ready"},
        auth_refs={"Authorization": ref},
    )
    seen = []

    def respond(request):
        seen.append(request.url.path)
        return httpx.Response(status, json={"detail": "unauthorized"})

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond))
    suite = validate_suite(
        {
            "id": "one",
            "tests": [
                {
                    "id": "one",
                    "name": "query",
                    "category": "happy_path",
                    "method": "GET",
                    "path": "/records",
                    "expected_status": 200,
                }
            ],
        }
    )
    result = await execute_existing(
        settings, env, suite, {}, "disabled", target_policy=([target], ["127.0.0.1/32"])
    )
    assert result["result"] is None
    assert "认证准备未通过" in result["environment"]["error"]
    assert seen == ["/ready"]


def test_reusing_existing_environment_does_not_repeat_auth_questions(tmp_path):
    def unexpected(*args):
        raise AssertionError("existing environment must be reused")

    args = SimpleNamespace(auth_env=[], auth_ref=[], clear_auth=False, _reuse_auth=True)
    value = {"environment": {"mode": "existing", "base_url": "http://127.0.0.1:9123"}}
    _configure_auth(
        args,
        SimpleNamespace(enabled=True, choose=unexpected),
        value,
        SimpleNamespace(access_root=tmp_path),
    )
    assert value["environment"]["auth_mode"] == "none"


def test_temporary_environment_does_not_accept_login_credentials(tmp_path):
    from app.cli.project_commands import InputError

    with pytest.raises(InputError, match="临时环境不处理通用登录"):
        _configure_auth(
            SimpleNamespace(auth_env=["Authorization=TOKEN"]),
            SimpleNamespace(enabled=False),
            {"environment": {"mode": "temporary"}},
            object(),
        )


@pytest.mark.asyncio
async def test_discovery_provider_protocol_is_independent_from_suite_review(tmp_path, monkeypatch):
    from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider

    settings = settings_for(tmp_path)
    settings.llm_api_key, settings.llm_model = "test-key", "test-model"
    provider = OpenAICompatibleLlmProvider(settings)
    seen = []

    async def message(payload, timeout):
        seen.append(payload)
        return {
            "content": json.dumps(
                {
                    "api_schema": {"endpoints": []},
                    "catalog": [],
                    "evidence": {},
                    "explanation": "信息不足",
                }
            )
        }

    monkeypatch.setattr(provider, "_message", message)
    result = await provider.discover(
        [], context={"output_schema": {}}, system_prompt="first-use data", allow_tools=True
    )
    assert result["final"]["catalog"] == []
    assert {t["function"]["name"] for t in seen[0]["tools"]} == {
        "list_materials",
        "search_code",
        "read_source",
    }
    assert "get_test_cases" not in json.dumps(seen[0]["messages"])
    await provider.discover([], context={}, system_prompt="first-use data", allow_tools=False)
    assert "tools" not in seen[1] and "output_schema" in seen[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_openapi_preparation_needs_local_owner_confirmation(tmp_path, monkeypatch):
    from app.api.v1.routes import projects
    from app.core.exceptions import InvalidInputError

    class Registry:
        def __init__(self, *args):
            pass

        async def get(self, *args):
            return SimpleNamespace(last_path=str(tmp_path))

        async def verify_checkout(self, *args):
            pass

    monkeypatch.setattr(projects, "ProjectService", Registry)
    request = projects.PreparationRequest(
        kind="suite_from_project",
        environment={"mode": "existing", "base_url": "http://127.0.0.1:9123", "readiness": {}},
        openapi_path="/openapi.json",
        confirmed_target="http://127.0.0.1:9123",
    )
    with pytest.raises(InvalidInputError, match="本地 CLI"):
        await projects.prepare_project(
            "p",
            request,
            object(),
            settings_for(tmp_path),
            SimpleNamespace(state=SimpleNamespace(local_principal="browser")),
        )


@pytest.mark.asyncio
async def test_openapi_fetch_preserves_json_with_token_schema(tmp_path, monkeypatch):
    from app.analysis.openapi_index import index_openapi
    from app.services.openapi_material import fetch_openapi

    target = "http://127.0.0.1:9123"
    env = EnvironmentInput(mode="existing", base_url=target, readiness={"path": "/ready"})
    document = {
        "openapi": "3.1.0",
        "paths": {"/api/interview-options": {"get": {}}},
        "components": {
            "schemas": {
                "Login": {
                    "properties": {
                        "access_token": {"type": "string", "example": "example-value"},
                    }
                }
            }
        },
    }
    monkeypatch.setattr(
        httpx,
        "AsyncHTTPTransport",
        lambda **kw: httpx.MockTransport(lambda request: httpx.Response(200, json=document)),
    )
    text = await fetch_openapi(
        settings_for(tmp_path),
        env,
        "/openapi.json",
        {"base_url": target, "allowed_networks": ["127.0.0.1/32"]},
    )
    assert list(index_openapi(text)) == ["GET /api/interview-options"]
    assert '"access_token"' in text and "example-value" not in text


def test_discovery_budget_preserves_tool_message_identity():
    from app.providers.llm.openai_compatible import _fit_discovery_payload

    messages = [{"role": "system", "content": "keep this"}]
    for i in range(10):
        messages.append(
            {
                "role": "tool",
                "tool_call_id": str(i),
                "content": json.dumps(
                    {
                        "path": f"routes/{i}.py",
                        "source_id": f"source-{i}",
                        "text": '1|return {"item": "value"}\n' * 200,
                    }
                ),
            }
        )
    payload = {"messages": messages, "response_format": {"type": "json_object"}}
    assert len(json.dumps(payload, ensure_ascii=False)) > 32000
    _fit_discovery_payload(payload)
    assert len(json.dumps(payload, ensure_ascii=False)) <= 32000
    assert messages[0]["content"] == "keep this"
    for i, message in enumerate(messages[1:]):
        result = json.loads(message["content"])
        assert message["tool_call_id"] == str(i)
        assert result["source_id"] == f"source-{i}"
        assert result["path"] == f"routes/{i}.py"
