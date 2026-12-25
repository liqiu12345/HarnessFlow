"""Focused checks for bounded live retries and their safety boundaries."""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.environments import http_execution
from app.schemas.environment import EnvironmentInput
from app.services.recovery_actions import LiveHttpRecovery, RecoveryPolicy
from tests.test_recovery_facts import suite


async def execute(monkeypatch, handler, budget=1, timeout=0.1):
    class Transport(httpx.MockTransport):
        def authorize(self, url):
            pass

    monkeypatch.setattr(http_execution, "TargetTransport", lambda *a, **kw: Transport(handler))
    original_sleep = asyncio.sleep
    monkeypatch.setattr(http_execution.asyncio, "sleep", lambda _: original_sleep(0))
    env = EnvironmentInput(
        mode="existing",
        base_url="http://127.0.0.1:8000",
        readiness={"path": "/ready", "timeout_seconds": 0.01},
    )
    return await http_execution.execute_http(
        env,
        suite(),
        allowed_targets=[env.base_url],
        headers={},
        recovery_budget=budget,
        timeout_seconds=timeout,
    )


@pytest.mark.parametrize("budget", [0, 1])
async def test_503_only_extends_after_initial_readiness_budget(monkeypatch, budget):
    start = time.monotonic()

    def handler(request):
        if request.url.path == "/ready" and time.monotonic() - start < 0.025:
            return httpx.Response(503)
        return httpx.Response(200, json={"status": "ok"})

    out = await execute(monkeypatch, handler, budget)
    attempts = out["environment"]["recovery"]["attempts"]
    assert len(attempts) == budget
    assert bool(out["result"]) is bool(budget)
    if budget:
        assert attempts[0]["initial_status"] == 503
        assert attempts[0]["result"] == "passed"


@pytest.mark.parametrize("persistent", [False, True])
async def test_acceptance_timeout_replays_once_and_persistent_failure_stops(
    monkeypatch, persistent
):
    calls = 0

    def handler(request):
        nonlocal calls
        if request.url.path == "/health":
            calls += 1
            if calls == 1 or persistent:
                raise httpx.ReadTimeout("untrusted diagnostic", request=request)
        return httpx.Response(200)

    out = await execute(monkeypatch, handler)
    assert calls == 2
    assert out["result"]["failed"] == int(persistent)
    assert len(out["environment"]["recovery"]["attempts"]) == 1
    if persistent:
        assert out["environment"]["facts"]["error_code"] == "RESPONSE_TIMEOUT"


async def test_permanent_503_stops_within_total_deadline(monkeypatch):
    out = await execute(monkeypatch, lambda request: httpx.Response(503), timeout=0.04)
    assert out["result"] is None
    assert len(out["environment"]["recovery"]["attempts"]) == 1
    assert out["environment"]["recovery"]["attempts"][0]["result"] == "failed"


@pytest.mark.parametrize("status", [400, 401, 403, 500])
async def test_other_http_failures_do_not_open_readiness_extension(monkeypatch, status):
    out = await execute(monkeypatch, lambda request: httpx.Response(status))
    assert out["environment"]["recovery"]["attempts"] == []


async def test_retry_response_still_must_pass_assertions(monkeypatch):
    calls = 0

    def handler(request):
        nonlocal calls
        if request.url.path == "/health":
            calls += 1
            if calls == 1:
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(500)
        return httpx.Response(200)

    out = await execute(monkeypatch, handler)
    assert calls == 2 and out["result"]["failed"] == 1
    assert out["environment"]["recovery"]["attempts"][0]["result"] == "failed"


async def test_one_token_is_shared_between_readiness_and_all_requests():
    recovery = LiveHttpRecovery(1, deadline=time.monotonic() + 10)
    assert recovery.begin(category="SERVICE_READY_ERROR", pattern="503", action="wait")
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.ReadTimeout):
            await recovery.request(client, "GET", "http://test/health")
    assert calls == 1 and len(recovery.attempts) == 1


@pytest.mark.parametrize(
    "change", ["setup", "post", "body", "poll", "sse", "existing", "compose", "zero"]
)
def test_controller_only_grants_safe_runtime_capability(change):
    settings = Settings(_env_file=None)
    test = SimpleNamespace(method="GET", body=None, poll=None, response_mode="json")
    values = dict(mode="temporary", provider="legacy", setup_commands=[], tests=[test])
    if change == "setup":
        values["setup_commands"] = ["seed"]
    elif change == "existing":
        values["mode"] = "existing"
    elif change == "compose":
        values["provider"] = "compose"
    elif change == "zero":
        settings.recovery_base_retry_count = 0
    else:
        field, value = {
            "post": ("method", "POST"),
            "body": ("body", {}),
            "poll": ("poll", object()),
            "sse": ("response_mode", "sse"),
        }[change]
        setattr(test, field, value)
    assert RecoveryPolicy.live_retry_budget(settings, **values) == 0


async def test_timeout_result_survives_strict_trusted_evidence_roundtrip(monkeypatch, tmp_path):
    from app.security.evidence import EvidenceStore

    def handler(request):
        if request.url.path == "/health":
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200)

    out = await execute(monkeypatch, handler)
    settings = Settings(
        _env_file=None,
        workspace_root=tmp_path / "workspace",
        trusted_evidence_root=tmp_path / "vault",
    )
    store = EvidenceStore(settings)
    attempt = store.start("timeout-evidence", suite().model_dump(mode="json"), {}, "temporary")
    attempt.finish(out)
    sealed = store.read(attempt.reference, audit_id="timeout-evidence")
    assert sealed["result"]["tests"][0]["error_code"] == "RESPONSE_TIMEOUT"
    assert sealed["environment"]["recovery"]["attempts"][0]["result"] == "failed"


@pytest.mark.parametrize(
    "name,allowed", [("api_acceptance", True), ("api_acceptance_retry_1", False)]
)
async def test_container_retry_cannot_receive_another_live_retry_token(tmp_path, name, allowed):
    from unittest.mock import AsyncMock

    from app.models import audit_artifact  # noqa: F401
    from app.security.evidence import EvidenceStore
    from app.services.acceptance_execution_service import AcceptanceExecutionService

    settings = Settings(
        _env_file=None,
        workspace_root=tmp_path / "workspace",
        trusted_evidence_root=tmp_path / "vault",
    )
    attempt = EvidenceStore(settings).start(
        "budget-test", suite().model_dump(mode="json"), {}, "temporary"
    )
    runner = SimpleNamespace(run_acceptance=AsyncMock(return_value={"exit_code": 0}))
    repo = SimpleNamespace(
        create=AsyncMock(side_effect=lambda step: step),
        save=AsyncMock(side_effect=lambda step: step),
    )
    service = AcceptanceExecutionService(
        settings=settings,
        step_repo=repo,
        sandbox_runner=runner,
        evidence_parser=SimpleNamespace(parse=lambda *a: []),
        recovery_advisor=None,
    )
    job = SimpleNamespace(
        id="budget-test",
        startup_command="python app.py",
        service_port=8000,
        sandbox_image="unused",
        summary={"trusted_evidence": {"reference": attempt.reference}},
    )
    await service._execute_step(
        job=job,
        name=name,
        workspace=tmp_path / "workspace",
        audit_input=tmp_path / "input",
        llm_policy="disabled",
        env_files=[],
        llm_adapters=[],
        setup_commands=[],
    )
    assert runner.run_acceptance.call_args.kwargs["live_recovery_enabled"] is allowed


async def test_readiness_deadline_does_not_erase_observed_503(monkeypatch):
    calls = 0

    async def handler(request):
        nonlocal calls
        if request.url.path == "/ready":
            calls += 1
            if calls == 1:
                return httpx.Response(503)
            if calls == 2:
                await real_sleep(10)
                raise httpx.ReadTimeout("deadline clipped probe", request=request)
        return httpx.Response(200)

    class Transport(httpx.MockTransport):
        def authorize(self, url):
            pass

    monkeypatch.setattr(http_execution, "TargetTransport", lambda *a, **kw: Transport(handler))
    env = EnvironmentInput(
        mode="existing",
        base_url="http://127.0.0.1:8000",
        readiness={"path": "/ready", "timeout_seconds": 0.1},
    )
    # Let the second request begin inside the initial window.
    real_sleep = asyncio.sleep
    monkeypatch.setattr(
        http_execution.asyncio, "sleep", lambda delay: real_sleep(min(delay, 0.001))
    )
    out = await http_execution.execute_http(
        env,
        suite(),
        allowed_targets=[env.base_url],
        headers={},
        recovery_budget=1,
        timeout_seconds=5,
    )
    assert out["result"]["failed"] == 0
    attempts = out["environment"]["recovery"]["attempts"]
    assert len(attempts) == 1 and attempts[0]["initial_status"] == 503
