import copy
import json
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.quality.project_gate import evaluate_project_gate
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.security.artifacts import public_content
from app.security.evidence import EvidenceStore
from app.security.files import SecurityError, write_private


def suite():
    return AcceptanceTestSuite.model_validate(
        {
            "id": "security",
            "tests": [
                {
                    "id": "health",
                    "name": "health",
                    "method": "GET",
                    "path": "/health",
                    "category": "happy_path",
                    "expected_status": 200,
                    "assertions": [{"path": "ok", "operator": "equals", "expected": True}],
                }
            ],
        }
    )


def payload(passed=True):
    return {
        "environment": {"api_executed": True, "preparation": "passed"},
        "result": {
            "total": 1,
            "passed": int(passed),
            "failed": int(not passed),
            "tests": [
                {
                    "test_id": "health",
                    "name": "health",
                    "passed": passed,
                    "duration_ms": 1,
                    "status_code": 200,
                    "failures": [] if passed else ["expected ok=true"],
                }
            ],
        },
    }


@pytest.fixture
def attempt(tmp_path):
    settings = Settings(
        _env_file=None,
        workspace_root=tmp_path / "jobs",
        trusted_evidence_root=tmp_path / "trusted",
        local_access_root=tmp_path / "access",
    )
    store = EvidenceStore(settings)
    return store.start(
        "security-audit", suite().model_dump(mode="json"), {"commit": "fixed"}, "temporary"
    )


def test_valid_results_are_bound_and_immutable(attempt):
    attempt.finish(payload())
    assert attempt.store.read(attempt.reference, audit_id="security-audit")["result"]["passed"] == 1
    with pytest.raises(SecurityError):
        attempt.finish(payload())
    with pytest.raises(SecurityError):
        attempt.store.read(attempt.reference, audit_id="other-task")
    assert (attempt.inputs / "suite.json").stat().st_mode & 0o222 == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", [None, "aggregate", "passed_skip", "undeclared", "http_sent"])
async def test_readonly_empty_data_skip_is_verified_without_allowing_forgery(tmp_path, tamper):
    import httpx

    from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
    from app.schemas.api_schema import ApiSchemaDocument
    from app.services.basic_acceptance import ReadBinding, build_basic_suite

    plan = await build_basic_suite(
        ApiSchemaDocument.model_validate(
            {
                "endpoints": [
                    {
                        "name": "列表",
                        "method": "GET",
                        "path": "/items",
                        "expected_json": {"items": []},
                    },
                    {"name": "详情", "method": "GET", "path": "/items/{id}"},
                ]
            }
        ),
        [
            ReadBinding(
                source="GET /items",
                target="GET /items/{id}",
                variable="selected",
                json_path="$.items[0].id",
                template="/items/{{selected}}",
            )
        ],
    )
    result = await HttpAcceptanceRunner(
        client_factory=lambda **kw: httpx.AsyncClient(
            **kw, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"items": []}))
        )
    ).run(plan, "http://test")
    data = {
        "environment": {"api_executed": True, "preparation": "passed"},
        "result": result.model_dump(mode="json"),
    }
    if tamper == "aggregate":
        data["result"]["skipped"] = 0
    elif tamper == "passed_skip":
        data["result"]["tests"][1]["passed"] = True
    elif tamper == "undeclared":
        plan.tests[1].skip_if_missing = []
    elif tamper == "http_sent":
        data["result"]["tests"][1]["status_code"] = 200
    store = EvidenceStore(
        Settings(
            _env_file=None,
            workspace_root=tmp_path / "jobs",
            trusted_evidence_root=tmp_path / "trusted",
        )
    )
    attempt = store.start("skip-verification", plan.model_dump(mode="json"), {}, "temporary")
    if tamper:
        with pytest.raises(SecurityError):
            attempt.finish(data)
    else:
        attempt.finish(data)
        verified = store.read(attempt.reference)["result"]
        assert (verified["passed"], verified["failed"], verified["skipped"]) == (1, 0, 1)


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "unknown", "aggregate", "flag", "string_bool"]
)
def test_invalid_or_partial_results_cannot_become_evidence(attempt, change):
    data = payload()
    if change == "missing":
        data["result"]["tests"] = []
    if change == "duplicate":
        data["result"]["tests"] *= 2
    if change == "unknown":
        data["result"]["tests"][0]["test_id"] = "other"
    if change == "aggregate":
        data["result"]["passed"] = 100
    if change == "flag":
        data["environment"]["api_executed"] = False
    if change == "string_bool":
        data["result"]["tests"][0]["passed"] = "true"
    with pytest.raises(SecurityError):
        attempt.finish(data)
    with pytest.raises(SecurityError):
        attempt.store.read(attempt.reference)


@pytest.mark.parametrize(
    "key,value",
    [
        ("audit_id", "other"),
        ("attempt_id", "other"),
        ("suite_digest", "other"),
        ("code_snapshot", {"commit": "other"}),
    ],
)
def test_other_task_suite_or_attempt_envelope_is_rejected(attempt, key, value):
    binding = copy.deepcopy(attempt.binding)
    binding[key] = value
    with pytest.raises(SecurityError):
        attempt.validate_envelope({"version": 1, "binding": binding, "payload": payload()})


def test_workspace_forgery_is_not_a_result_source(attempt, tmp_path):
    work = tmp_path / "jobs/security-audit/workspace"
    work.mkdir(parents=True)
    (work / ".audit-acceptance-result.json").write_text(json.dumps(payload()))
    with pytest.raises(SecurityError):
        attempt.store.read(attempt.reference)
    attempt.finish(payload(False))
    trusted = attempt.store.read(attempt.reference)
    assert trusted["result"]["failed"] == 1
    gate = evaluate_project_gate(
        audit_id="security-audit",
        policy={},
        comparison={"baseline_audit_id": "base", "comparable": True},
        dispositions=[],
        api_results=trusted["result"]["tests"],
        api_executed=True,
        scan_status="success",
        evidence_path=None,
        trusted_evidence={"state": "verified"},
    )
    assert gate["status"] == "fail"


def test_changed_result_and_suite_are_detected(attempt):
    attempt.finish(payload())
    (attempt.directory / "final.json").chmod(0o600)
    write_private(attempt.directory / "final.json", {"fake": True})
    with pytest.raises(SecurityError):
        attempt.store.read(attempt.reference)
    (attempt.inputs / "suite.json").chmod(0o600)
    write_private(attempt.inputs / "suite.json", {"id": "replaced", "tests": []})
    with pytest.raises(SecurityError):
        attempt.suite()


def test_output_symlinks_and_overlapping_evidence_root_are_rejected(attempt, tmp_path):
    target = tmp_path / "outside"
    target.write_text("sentinel")
    (attempt.directory / "final.json").symlink_to(target)
    with pytest.raises(OSError):
        attempt.finish(payload())
    assert target.read_text() == "sentinel"
    with pytest.raises(SecurityError):
        EvidenceStore(
            Settings(
                _env_file=None,
                workspace_root=tmp_path / "jobs",
                trusted_evidence_root=tmp_path / "jobs/vault",
            )
        )


@pytest.mark.parametrize(
    "kind,location",
    [
        ("audit_request_json", "request.json"),
        ("report_json", "workspace/forged.json"),
        ("report_json", "../../outside"),
        ("llm_mock_rules_json", "audit-input/llm_mock_rules.json"),
    ],
)
def test_registered_internal_or_workspace_artifacts_are_not_downloadable(tmp_path, kind, location):
    settings = Settings(
        _env_file=None, workspace_root=tmp_path / "jobs", local_access_root=tmp_path / "access"
    )
    job = SimpleNamespace(id="task")
    artifact = SimpleNamespace(artifact_type=kind, path=str(tmp_path / "jobs/task" / location))
    with pytest.raises((SecurityError, OSError)):
        public_content(settings, job, artifact)


def test_public_artifacts_recheck_links_and_redact_runtime_credentials(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        workspace_root=tmp_path / "jobs",
        local_access_root=tmp_path / "access",
        environment_allowed_credentials=["SECURITY_TEST_SECRET"],
    )
    monkeypatch.setenv("SECURITY_TEST_SECRET", "unique-fake-secret")
    path = tmp_path / "jobs/task/report.json"
    path.parent.mkdir(parents=True)
    path.write_text("response echoed unique-fake-secret")
    artifact = SimpleNamespace(artifact_type="report_json", path=str(path))
    assert "unique-fake-secret" not in public_content(
        settings, SimpleNamespace(id="task"), artifact
    )
    path.unlink()
    outside = tmp_path / "outside"
    outside.write_text("protected")
    path.symlink_to(outside)
    with pytest.raises(SecurityError):
        public_content(settings, SimpleNamespace(id="task"), artifact)


def test_hardlink_output_is_rejected_without_truncating_target(tmp_path):
    import os

    target = tmp_path / "private"
    target.write_text("must stay intact")
    linked = tmp_path / "linked"
    os.link(target, linked)
    with pytest.raises(SecurityError):
        write_private(linked, {"replacement": True})
    assert target.read_text() == "must stay intact"


@pytest.mark.parametrize("value", [None, {}, {"tests": []}])
def test_empty_executed_output_cannot_be_sealed(attempt, value):
    data = payload()
    data["result"] = value
    with pytest.raises(SecurityError):
        attempt.finish(data)


def test_truncated_final_is_not_usable(attempt):
    attempt.finish(payload())
    path = attempt.directory / "final.json"
    path.chmod(0o600)
    path.write_text('{"version":1,')
    with pytest.raises(SecurityError):
        attempt.store.read(attempt.reference)


def test_only_isolated_gateway_trace_is_exported(attempt, monkeypatch):
    from app.security.artifacts import export_mock_trace

    settings = attempt.store.settings
    settings.environment_allowed_credentials = ["TRACE_FAKE_KEY"]
    monkeypatch.setenv("TRACE_FAKE_KEY", "trace-test-key")
    source = attempt.directory / "gateway-trace.jsonl"
    source.write_text('{"model":"trace-test-key"}\n')
    assert export_mock_trace(settings, attempt, source) == 1
    result = settings.workspace_root / attempt.reference["audit_id"] / "llm-call-traces.jsonl"
    assert "trace-test-key" not in result.read_text()
    assert result.stat().st_mode & 0o077 == 0
    source.unlink()
    source.symlink_to(result)
    with pytest.raises(SecurityError):
        export_mock_trace(settings, attempt, source)
