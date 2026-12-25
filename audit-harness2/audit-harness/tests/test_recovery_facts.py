"""Focused checks for observation types, trusted readiness, and centralized retry decisions."""

import asyncio
import copy
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.environments import http_execution
from app.environments.security import TargetPolicyError
from app.quality.execution_facts import verified_service_state
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.environment import EnvironmentInput
from app.schemas.execution_facts import ExecutionFacts, FailureCode
from app.services.quality_service import QualityService
from app.services.recovery_actions import RecoveryActionRegistry, RecoveryPolicy


def suite():
    return AcceptanceTestSuite(
        id="fixed",
        tests=[
            {
                "id": "health",
                "name": "health",
                "method": "GET",
                "path": "/health",
                "category": "happy_path",
                "expected_status": 200,
            }
        ],
    )


async def observe(monkeypatch, handler):
    class Transport(httpx.MockTransport):
        def authorize(self, url):
            pass

    monkeypatch.setattr(http_execution, "TargetTransport", lambda *a, **kw: Transport(handler))
    env = EnvironmentInput(
        mode="existing",
        base_url="http://127.0.0.1:8000",
        readiness={"path": "/health", "timeout_seconds": 0.01},
    )
    return await http_execution.execute_http(
        env, suite(), allowed_targets=[env.base_url], headers={}
    )


@pytest.mark.parametrize(
    "exception,code",
    [
        (httpx.ConnectError, FailureCode.CONNECTION_FAILED),
        (httpx.ReadTimeout, FailureCode.RESPONSE_TIMEOUT),
        (httpx.RemoteProtocolError, FailureCode.UNKNOWN),
        (TargetPolicyError, FailureCode.POLICY_REJECTED),
    ],
)
async def test_http_records_exception_type_without_matching_message(monkeypatch, exception, code):
    def handler(request):
        raise exception("service not ready; Application startup complete", request=request)

    result = await observe(monkeypatch, handler)
    assert result["environment"]["facts"]["error_code"] == code
    assert result["environment"]["facts"]["phase"] == "readiness"
    assert not result["environment"]["api_executed"]


async def test_later_connection_error_does_not_hide_response_timeout(monkeypatch):
    calls = 0
    original_sleep = asyncio.sleep
    monkeypatch.setattr(http_execution.asyncio, "sleep", lambda _: original_sleep(0))

    def handler(request):
        nonlocal calls
        calls += 1
        exception = httpx.ReadTimeout if calls == 1 else httpx.ConnectError
        raise exception("same diagnostic", request=request)

    result = await observe(monkeypatch, handler)
    assert calls > 1
    assert result["environment"]["facts"]["error_code"] == "RESPONSE_TIMEOUT"


async def test_auth_failure_is_not_a_connectivity_retry(monkeypatch):
    result = await observe(monkeypatch, lambda request: httpx.Response(401))
    assert result["environment"]["facts"]["error_code"] == "AUTHENTICATION_FAILED"


def report(provider="legacy", mode="temporary"):
    return {
        "audit_id": "facts-audit",
        "status": "passed",
        "passed": True,
        "llm_policy": "disabled",
        "trusted_evidence": {
            "state": "verified",
            "reference": {"audit_id": "facts-audit", "attempt_id": "facts-attempt"},
        },
        "environment": {
            "mode": mode,
            "provider": provider,
            "preparation": "passed",
            "readiness": {"status": "passed"},
            "cleanup": {"status": "passed"},
            "deployment": {
                "status": "reported_match" if mode == "existing" else "built_from_snapshot"
            },
            "facts": ExecutionFacts(phase="completed", service_state="ready").model_dump(
                mode="json"
            ),
        },
        "steps": [{"name": "api_acceptance", "status": "passed", "stdout_tail": ""}],
        "dependency_image": {"cache_hit": True},
        "api_validation": {
            "executed": True,
            "generated_tests": 1,
            "passed_tests": 1,
            "results": [{"test_id": "health", "passed": True}],
        },
        "code_review": {
            "scan_status": "success",
            "counts": {},
            "comparison": {"baseline_audit_id": "base", "comparable": True, "items": []},
        },
    }


@pytest.mark.parametrize(
    "provider,mode", [("legacy", "temporary"), ("compose", "temporary"), ("legacy", "existing")]
)
def test_all_providers_share_verified_readiness_without_startup_logs(provider, mode):
    quality = QualityService().build(report(provider, mode))
    assert quality["metrics"]["service_started"] is True
    assert quality["gate"]["status"] == "pass"


@pytest.mark.parametrize("change", ["missing", "unverified", "wrong_audit", "cancelled", "version"])
def test_logs_or_preparation_flags_cannot_substitute_for_current_evidence(change):
    data = report()
    data["steps"][0]["stdout_tail"] = "Application startup complete"
    if change == "missing":
        data["environment"].pop("facts")
    elif change == "unverified":
        data["trusted_evidence"]["state"] = "pending"
    elif change == "wrong_audit":
        data["trusted_evidence"]["reference"]["audit_id"] = "another-audit"
    elif change == "cancelled":
        data["status"] = "cancelled"
    else:
        data["environment"]["facts"]["version"] = 99
    assert verified_service_state(data) is None
    quality = QualityService().build(data)
    assert quality["gate"]["status"] != "pass"
    assert "服务未就绪或已退出" not in quality["gate"]["blocking_reasons"]


def eligibility(code=FailureCode.CONNECTION_FAILED, **overrides):
    policy = RecoveryPolicy(Settings(_env_file=None), RecoveryActionRegistry())
    environment = {
        "api_executed": False,
        "cleanup": {"status": "passed"},
        "facts": ExecutionFacts(
            phase="readiness",
            service_state="not_ready",
            application_state="running",
            error_code=code,
        ).model_dump(mode="json"),
    }
    values = dict(
        environment=environment,
        mode="temporary",
        provider="legacy",
        setup_commands=[],
        tests=suite().tests,
        evidence_verified=True,
    )
    values.update(overrides)
    return policy, policy.assess(**values)


@pytest.mark.parametrize(
    "code", [FailureCode.APPLICATION_EXITED, FailureCode.RESPONSE_TIMEOUT, FailureCode.UNKNOWN]
)
def test_permanent_exit_response_timeout_and_unknown_cause_stop(code):
    policy, decision = eligibility(code)
    assert not decision.allowed
    assert (
        policy.plan([{"action": "rerun_acceptance_once", "trust_level": "HIGH"}], decision)[0] == []
    )


@pytest.mark.parametrize("change", ["setup", "write", "existing", "unverified", "cleanup"])
def test_wait_policy_preserves_side_effect_and_evidence_boundaries(change):
    changes = {
        "setup": {"setup_commands": ["seed"]},
        "write": {"tests": [SimpleNamespace(method="POST")]},
        "existing": {"mode": "existing"},
        "unverified": {"evidence_verified": False},
    }
    if change == "cleanup":
        data = copy.deepcopy(report()["environment"])
        data["facts"] = ExecutionFacts(
            phase="readiness",
            service_state="not_ready",
            application_state="running",
            error_code=FailureCode.CONNECTION_FAILED,
        ).model_dump(mode="json")
        data["cleanup"] = {"status": "failed"}
        changes[change] = {"environment": data}
    assert not eligibility(**changes[change])[1].allowed


def test_only_eligible_action_can_use_budget_and_zero_budget_does_not_retry():
    policy, decision = eligibility()
    assert decision.allowed
    candidates = [
        {"action": "rerun_acceptance_once", "trust_level": "HIGH"},
        {"action": "rerun_acceptance_with_same_inputs", "trust_level": "LOW"},
    ]
    actions, budget = policy.plan(candidates, decision)
    assert budget == 1 and [a.name for a in actions] == ["rerun_acceptance_with_same_inputs"]
    policy.settings.recovery_base_retry_count = 0
    assert policy.plan(candidates, decision)[0] == []
