"""Topic 12 coverage through the discovery loop, compiler and HTTP runner."""

import httpx
import pytest

from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
from app.core.config import Settings
from app.services.acceptance_feedback import correct_acceptance, effective_result
from app.services.interface_compilation import compile_draft


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,payload,status",
    [
        (
            "data[].children[].key",
            {"data": [{"children": []}, {"children": [{"key": "x"}]}]},
            "pass",
        ),
        ("payload.rows[].ref", {"payload": {"rows": [{"ref": "x"}]}}, "pass"),
        ("lookup.record.external_key", {"lookup": {"record": {"external_key": "x"}}}, "pass"),
        ("payload.rows[].ref", {"payload": {"rows": []}}, "skip"),
        ("payload.rows[].ref", {"payload": {"rows": [{"wrong": "x"}]}}, "fail"),
    ],
)
async def test_dynamic_sources(path, payload, status):
    endpoints = ["/lookup", "/records/{key}", "/records/{key}/history"]
    evidence = ["routes.py"]
    value = {
        "api_schema": {
            "endpoints": [
                {"name": endpoint, "method": "GET", "path": endpoint} for endpoint in endpoints
            ]
        },
        "evidence": {f"GET {endpoint}": evidence for endpoint in endpoints},
        "read_bindings": [
            {
                "source": "GET /lookup",
                "target": f"GET {endpoint}",
                "variable": "key",
                "json_path": path,
                "template": endpoint.replace("{key}", "{{key}}"),
                "response_evidence": evidence,
            }
            for endpoint in endpoints[1:]
        ],
    }
    _, suite, _, _ = await compile_draft(value, set(evidence), {"configured_auth_headers": []})

    def handler(request):
        if request.url.path == "/lookup":
            return httpx.Response(200, json=payload)
        assert request.url.path in {"/records/x", "/records/x/history"}
        return httpx.Response(200, json={})

    runner = HttpAcceptanceRunner(
        client_factory=lambda **kwargs: httpx.AsyncClient(
            **kwargs, transport=httpx.MockTransport(handler)
        )
    )
    result = await runner.run(suite, "http://fixture")
    assert (result.passed, result.skipped, result.failed) == {
        "pass": (3, 0, 0),
        "skip": (1, 2, 0),
        "fail": (1, 0, 2),
    }[status]
    if status != "pass":
        assert result.tests[1].dependency_status == (
            "no_sample" if status == "skip" else "extraction_failed"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("proposal", ["supported", "unread", "outside", "none"])
async def test_feedback_reuses_discovery_and_reruns_only_affected(tmp_path, proposal):
    raw = {"files": {"main.py": 'app.include_router(router, prefix="/api")'}, "skipped": []}
    _, suite, _, _ = await compile_draft(
        {
            "api_schema": {
                "endpoints": [
                    {"name": "records", "method": "GET", "path": "/records"},
                    {"name": "status", "method": "GET", "path": "/status"},
                ]
            },
            "evidence": {"GET /records": ["main.py"], "GET /status": ["main.py"]},
        },
        {"main.py"},
        {"configured_auth_headers": []},
    )

    class Provider:
        async def discover(self, transcript, *, context, **kwargs):
            assert context["execution_feedback"][0]["status_code"] == 404
            if not transcript:
                return {
                    "tool_calls": [
                        {"id": "read", "name": "read_source", "arguments": {"path": "main.py"}}
                    ]
                }
            assert 'prefix="/api"' in transcript[-1]["tool_results"][0]["text"]
            change = {
                "test_id": suite.tests[0].id,
                "kind": "path",
                "path": "//outside/records" if proposal == "outside" else "/api/records",
                "evidence": ["unread.py" if proposal == "unread" else "main.py"],
            }
            return {"final": {"changes": [] if proposal == "none" else [change]}}

    runner = HttpAcceptanceRunner(
        client_factory=lambda **kwargs: httpx.AsyncClient(
            **kwargs,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(404 if req.url.path == "/records" else 200, json={})
            ),
        )
    )
    initial = (await runner.run(suite, "http://fixture")).model_dump(mode="json")
    reruns = []

    async def rerun(revised):
        reruns.append(revised)
        return (await runner.run(revised, "http://fixture")).model_dump(mode="json")

    updated, record = await correct_acceptance(
        tmp_path, Settings(_env_file=None), Provider(), raw, suite, {"result": initial}, rerun
    )
    if proposal == "supported":
        assert record["status"] == "rerun"
        assert len(reruns) == 1
        assert [test.path for test in reruns[0].tests] == ["/api/records"]
        assert effective_result(initial, updated)["passed"] == 2
        assert suite.tests[0].path == "/records"
    else:
        assert updated is None and not reruns
        assert record["status"] == (
            "no_supported_correction" if proposal == "none" else "correction_rejected"
        )


@pytest.mark.asyncio
async def test_existing_environment_persists_both_attempts(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.environments import execution, http_execution
    from app.projects.onboarding import digest
    from app.schemas.environment import EnvironmentInput
    from app.security.evidence import EvidenceStore

    settings = Settings(_env_file=None, workspace_root=tmp_path / "jobs")
    raw = {"files": {"main.py": 'app.include_router(router, prefix="/api")'}, "skipped": []}
    _, suite, _, _ = await compile_draft(
        {
            "api_schema": {"endpoints": [{"name": "records", "method": "GET", "path": "/records"}]},
            "evidence": {"GET /records": ["main.py"]},
        },
        {"main.py"},
        {"configured_auth_headers": []},
    )

    async def fake_discover(*args, **kwargs):
        return (
            {
                "changes": [
                    {
                        "test_id": suite.tests[0].id,
                        "kind": "path",
                        "path": "/api/records",
                        "evidence": ["main.py"],
                    }
                ]
            },
            {"main.py"},
            [],
        )

    monkeypatch.setattr("app.services.acceptance_feedback.discover", fake_discover)
    monkeypatch.setattr(
        "app.services.acceptance_feedback.capture_feedback_material", lambda *a: raw
    )
    requests = []

    async def fake_execute(settings, environment, suite, snapshot, llm_policy, *, target_policy):
        assert target_policy == (
            settings.environment_allowed_targets,
            settings.environment_allowed_networks,
        )
        assert environment.base_url == "http://127.0.0.1:54321"

        def handler(request):
            requests.append(request.url.path)
            return httpx.Response(404 if request.url.path == "/records" else 200, json={})

        runner = HttpAcceptanceRunner(
            client_factory=lambda **kwargs: httpx.AsyncClient(
                **kwargs, transport=httpx.MockTransport(handler)
            )
        )
        result = await runner.run(suite, environment.base_url)
        return {"environment": {"api_executed": True}, "result": result.model_dump(mode="json")}

    monkeypatch.setattr(execution, "execute_existing", fake_execute)
    monkeypatch.setattr(http_execution, "execute_existing", fake_execute)
    store = EvidenceStore(settings)
    first = store.start("fixture", suite, {"commit": "test"}, "existing")
    job = SimpleNamespace(
        id="fixture",
        steps=[],
        summary={"trusted_evidence": {"reference": first.reference}},
        request_json={},
    )

    async def start(*args):
        return SimpleNamespace(id="step", command=None)

    async def save(*args):
        pass

    async def finish(step, result):
        return result

    service = SimpleNamespace(
        settings=settings,
        step_repo=SimpleNamespace(save=save),
        _start_step=start,
        _finish_step=finish,
    )
    request = SimpleNamespace(
        environment=EnvironmentInput(
            mode="existing", base_url="http://127.0.0.1:54321", readiness={}
        ),
        llm_policy="disabled",
        preparation_metadata={"coverage": "basic_readonly", "source_digest": digest(raw)},
    )
    step, _ = await execution.execute_environment(
        service, job=job, request=request, workspace=tmp_path, audit_input=tmp_path
    )
    assert step["exit_code"] == 0
    evidence = step["metadata"]["environment"]
    feedback = evidence["acceptance_feedback"]
    assert evidence["interface_coverage"] == {"compiled": 1, "requested": 1, "passed": 1}
    assert feedback["status"] == "corrected"
    assert requests == ["/records", "/api/records"]
    assert store.read(feedback["initial_reference"])["result"]["failed"] == 1
    assert store.read(feedback["rerun_reference"])["result"]["passed"] == 1


@pytest.mark.asyncio
async def test_extraction_feedback_replays_upstream_and_consumers(tmp_path):
    evidence = ["routes.py"]
    raw = {"files": {"routes.py": 'def lookup(): return {"item": {"key": "x"}}'}, "skipped": []}
    _, suite, _, _ = await compile_draft(
        {
            "api_schema": {
                "endpoints": [
                    {"name": "lookup", "method": "GET", "path": "/lookup"},
                    {"name": "detail", "method": "GET", "path": "/items/{key}"},
                ]
            },
            "evidence": {"GET /lookup": evidence, "GET /items/{key}": evidence},
            "read_bindings": [
                {
                    "source": "GET /lookup",
                    "target": "GET /items/{key}",
                    "variable": "key",
                    "json_path": "item.old_key",
                    "template": "/items/{{key}}",
                }
            ],
        },
        set(evidence),
        {"configured_auth_headers": []},
    )
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"item": {"key": "x"}})

    runner = HttpAcceptanceRunner(
        client_factory=lambda **kwargs: httpx.AsyncClient(
            **kwargs, transport=httpx.MockTransport(handler)
        )
    )
    initial = (await runner.run(suite, "http://fixture")).model_dump(mode="json")

    class Provider:
        async def discover(self, transcript, *, context, **kwargs):
            observed = context["execution_feedback"][0]
            assert observed["kind"] == "extraction"
            assert observed["response_shape"] == ["$.item.key: str"]
            if not transcript:
                return {
                    "tool_calls": [
                        {
                            "id": "read",
                            "name": "read_source",
                            "arguments": {"path": "routes.py"},
                        }
                    ]
                }
            return {
                "final": {
                    "changes": [
                        {
                            "test_id": observed["test_id"],
                            "kind": "extraction",
                            "export": observed["export"],
                            "extraction": {"json_path": "item.key", "value_type": "string"},
                            "evidence": evidence,
                        }
                    ]
                }
            }

    async def rerun(revised):
        return (await runner.run(revised, "http://fixture")).model_dump(mode="json")

    result, record = await correct_acceptance(
        tmp_path, Settings(_env_file=None), Provider(), raw, suite, {"result": initial}, rerun
    )
    assert record["status"] == "rerun"
    assert result["passed"] == 2
    assert requests == ["/lookup", "/lookup", "/items/x"]


@pytest.mark.asyncio
async def test_unread_route_or_response_evidence_only_blocks_affected_endpoint():
    value = {
        "api_schema": {
            "endpoints": [
                {"name": "source", "method": "GET", "path": "/source"},
                {"name": "detail", "method": "GET", "path": "/detail/{id}"},
                {"name": "other", "method": "GET", "path": "/other"},
            ]
        },
        "evidence": {
            "GET /source": ["read.py"],
            "GET /detail/{id}": ["read.py"],
            "GET /other": ["read.py"],
        },
        "route_evidence": {"GET /other": ["unread_mount.py"]},
        "read_bindings": [
            {
                "source": "GET /source",
                "target": "GET /detail/{id}",
                "variable": "id",
                "json_path": "data.id",
                "template": "/detail/{{id}}",
                "response_evidence": ["unread_response.py"],
            }
        ],
    }
    _, suite, _, _ = await compile_draft(value, {"read.py"}, {"configured_auth_headers": []})
    assert [test.path for test in suite.tests] == ["/source"]
    assert sum("未在本次查证中读取" in warning for warning in suite.warnings) == 2


@pytest.mark.parametrize("ambiguous", [False, True])
def test_observed_extraction_requires_unique_nested_field(ambiguous):
    from app.api_testing.read_extraction import response_shape
    from app.services.acceptance_feedback import observed_extraction

    body = {"payload": [{"entries": [{"reference": "fixture"}]}]}
    if ambiguous:
        body["payload"][0]["archived"] = [{"reference": "other"}]
    repaired = observed_extraction(
        {
            "extraction": {"json_path": "payload[].reference", "value_type": "string"},
            "response_shape": response_shape(body),
        }
    )
    if ambiguous:
        assert repaired is None
    else:
        assert repaired.json_path == "payload[].entries[].reference"
