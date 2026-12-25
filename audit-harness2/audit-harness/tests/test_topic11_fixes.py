"""Regression cases from the c817ecd review, using isolated data and no remote model."""

import asyncio
import json
from types import SimpleNamespace

from app.analysis.controller import LIMITS, AnalysisWorkspace, run_analysis
from app.analysis.inputs import capture
from app.analysis.narrative import accept_narrative, facts_view, publish_narrative
from app.analysis.suite_review import compile_proposal
from app.core.config import Settings
from app.projects.onboarding import atomic_json, git
from app.services.project_service import DEFAULT_POLICY
from tests.test_disposition_gate import _comparison, _gate
from tests.test_project_cli import repo as repo
from tests.test_project_cli import suite as suite
from tests.test_task_execution import queue as queue


def test_fixed_high_is_not_current_blocker_and_known_high_beats_missing():
    policy = {**DEFAULT_POLICY, "require_verified_deployment": True}
    environment = {"mode": "existing", "deployment": {"status": "unknown"}}
    fixed = _gate(
        policy=policy,
        comparison=_comparison("verified_fixed", "present_in_baseline"),
        current_findings=[],
    )
    assert fixed["status"] == "pass"
    blocked = _gate(
        policy=policy,
        environment=environment,
        current_findings=[{"fingerprint": "bug", "severity": "high"}],
    )
    assert blocked["status"] == "fail"
    assert "目标部署与本次代码的对应关系尚未确认" in blocked["blocking_reasons"]


def test_basic_existing_checks_pass_but_explicit_release_policy_requires_version():
    env = {"mode": "existing", "deployment": {"status": "unknown"}}
    assert _gate(policy=DEFAULT_POLICY, environment=env, current_findings=[])["status"] == "pass"
    assert (
        _gate(
            policy={**DEFAULT_POLICY, "require_verified_deployment": True},
            environment=env,
            current_findings=[],
        )["status"]
        == "inconclusive"
    )


def test_sensitive_and_derived_files_never_enter_tools(tmp_path):
    for name in (
        ".env",
        ".git/config",
        "secrets.py",
        ".audit-harness/reports/old.md",
        "logs/raw.txt",
        "node_modules/pkg/index.js",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("DUMMY_KEY_ONLY")
    (tmp_path / "source.py").write_text("value = 1")
    workspace = AnalysisWorkspace(tmp_path)
    assert set(workspace.files) == {"source.py"}
    for name in (".env", "../escape", ".git/config"):
        assert "error" in workspace.execute("read_source", {"path": name})
    assert "error" in workspace.execute("read_source", {"path": "source.py", "start": "bad"})


def test_file_view_is_immutable_and_test_tool_exposes_assertions(tmp_path, suite):
    path = tmp_path / "source.py"
    path.write_text("before")
    workspace = AnalysisWorkspace(tmp_path, suite=suite)
    path.write_text("after")
    assert "before" in workspace.execute("read_source", {"path": "source.py"})["text"]
    assert workspace.execute("get_test_cases", {"id": "health"})["tests"][0]["assertions"]


def test_invalid_arguments_and_json_truncation_are_bounded(tmp_path):
    workspace = AnalysisWorkspace(tmp_path, suite={"tests": [{"id": "large", "body": "x" * 30000}]})
    response = workspace.execute("get_test_cases", {})
    assert response["truncated"] is True
    assert len(json.dumps(response, ensure_ascii=False)) < LIMITS["tool_chars"]
    assert "error" in workspace.execute("get_test_cases", {"offset": "bad"})


async def test_total_deadline_stops_slow_provider(tmp_path, monkeypatch):
    monkeypatch.setitem(LIMITS, "seconds", 0.02)

    class Slow:
        async def complete(self, transcript):
            await asyncio.sleep(0.1)

    assert (await run_analysis(AnalysisWorkspace(tmp_path), Slow()))["status"] == "partial"


def test_free_text_cannot_replace_fact_and_advice_needs_sources():
    facts = facts_view(
        {
            "quality": {
                "readable": {"decision": "fail", "headline": "接口失败"},
                "gate": {"blocking_reasons": ["接口验收失败"]},
            },
            "api_validation": {"failed_tests": 1},
        }
    )
    assert (
        accept_narrative(
            facts,
            {
                **facts,
                "explanation": "全部成功，可以直接上线",
                "priorities": [{"action": "上线", "sources": []}],
            },
        )
        is None
    )
    accepted = accept_narrative(
        facts,
        {
            **facts,
            "explanation": "全部成功，可以直接上线",
            "priorities": [{"action": "检查失败断言", "sources": ["reason-1"]}],
        },
    )
    assert accepted["explanation"] == "接口失败"


def test_proposal_is_additive_and_read_only_policy_is_preserved(suite):
    original = json.loads(json.dumps(suite))
    result = {
        "suggestions": [
            {"extend_test": "health", "assertions": [{"path": "version", "operator": "exists"}]}
        ]
    }
    compile_proposal(suite, result, read_only=True)
    assert suite == original
    assert result["proposed_suite"]["tests"][0]["assertions"][:1] == suite["tests"][0]["assertions"]
    write = {**suite["tests"][0], "id": "create", "method": "POST"}
    denied = {"suggestions": [{"test": write}]}
    compile_proposal(suite, denied, read_only=True)
    assert "proposed_suite" not in denied


def test_capture_tracks_worktree_memory_and_committed_scope(repo, suite, tmp_path):
    settings = Settings(
        _env_file=None, workspace_root=tmp_path / "jobs", local_access_root=tmp_path / "access"
    )
    atomic_json(
        repo,
        ".audit-harness/project.json",
        {"version": 1, "acceptance": {"suite": ".audit-harness/tests/api-acceptance.json"}},
    )
    atomic_json(repo, ".audit-harness/tests/api-acceptance.json", suite)
    (repo / ".audit-harness/PROJECT.md").write_text("A requirement")
    files, memory, context, first = capture(
        repo, settings, config_path=".audit-harness/project.json"
    )
    assert memory["records"] and files["app.py"] == "value = 1\n"
    (repo / "app.py").write_text("value = 2\n")
    assert capture(repo, settings, config_path=".audit-harness/project.json")[3] != first
    head = git(repo, "rev-parse", "HEAD")
    committed = capture(
        repo, settings, config_path=".audit-harness/project.json", scope="commit", commit=head
    )
    assert committed[0]["app.py"] == "value = 1\n"
    assert committed[2]["kind"] == "impact"
    assert "+value = 1" in committed[2]["diff"]


async def test_database_claim_prevents_duplicate_narration(queue, monkeypatch):
    from app.models.audit_job import AuditJob

    execution = await queue.claim("worker")
    await queue.finish(execution, "passed")
    queue.settings.llm_api_key = "dummy"
    queue.settings.llm_model = "dummy"
    calls = []

    async def fake(report, provider, model):
        calls.append(1)
        await asyncio.sleep(0.02)
        return {"status": "completed", "facts_digest": "fixture", "priorities": []}

    monkeypatch.setattr("app.analysis.narrative.narrate", fake)

    async def publish():
        async with queue.factory() as session:
            job = await session.get(AuditJob, "task")
            report = {
                "quality": {
                    "readable": {"decision": "pass", "headline": "通过"},
                    "gate": {"blocking_reasons": []},
                }
            }
            await publish_narrative(job, report, queue.settings, session)
            await session.commit()

    await asyncio.gather(publish(), publish())
    assert len(calls) == 1


async def test_report_get_is_read_only_and_does_not_invoke_model(queue, monkeypatch):
    from app.api.v1.routes.audits import get_audit_report
    from app.repositories.audit_repository import AuditRepository

    async def forbidden(*args, **kwargs):
        raise AssertionError("GET must never invoke the provider")

    monkeypatch.setattr("app.analysis.narrative.publish_narrative", forbidden)
    async with queue.factory() as session:
        job = await AuditRepository(session).get("task")
        before = dict(job.summary)
        service = SimpleNamespace(settings=queue.settings, session=session)

        async def get(_id):
            return job

        service.get = get
        response = await get_audit_report("task", service)
        assert response.data.audit_id == "task"
        assert job.summary == before and not session.dirty


def test_cli_only_applies_proposal_with_explicit_flag(repo, suite, monkeypatch, tmp_path):
    from app.cli.main import main
    from app.projects.onboarding import digest
    from tests.test_project_cli import config
    from tests.test_run_flow import FlowClient, run_args

    config(repo, suite)
    settings = Settings(
        _env_file=None, workspace_root=tmp_path / "jobs", local_access_root=tmp_path / "access"
    )
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.cli.project_commands.tool_checks", lambda: {"git": True, "docker": True}
    )

    class Client(FlowClient):
        def prepare_project(self, project_id, payload):
            _, _, _, metadata = capture(repo, settings, config_path=payload["config_path"])
            proposed = json.loads(json.dumps(suite))
            proposed["tests"][0]["assertions"].append({"path": "version", "operator": "exists"})
            return {
                "metadata": metadata,
                "status": "completed",
                "suggestions": [],
                "proposed_suite": proposed,
                "before_digest": digest(suite),
            }

    client = Client(repo, suite)
    path = repo / ".audit-harness/tests/api-acceptance.json"
    original = path.read_bytes()
    assert main(run_args(repo, "--detach"), client) == 0
    assert path.read_bytes() == original
    assert main(run_args(repo, "--apply-suggestions", "--detach"), client) == 0
    assert len(json.loads(path.read_text())["tests"][0]["assertions"]) == 2
    assert client.payloads[-1]["preparation_metadata"]["analysis"]["applied"] is True


async def test_explicit_contract_assertion_survives_generation():
    from app.generators.acceptance_test_generator import SchemaAcceptanceTestGenerator
    from app.schemas.api_schema import ApiSchemaDocument

    schema = ApiSchemaDocument.model_validate(
        {
            "endpoints": [
                {
                    "name": "status",
                    "method": "GET",
                    "path": "/health",
                    "expected_json": {"status": "ok"},
                    "assertions": [{"path": "status", "operator": "equals", "expected": "ok"}],
                }
            ]
        }
    )
    suite = await SchemaAcceptanceTestGenerator().generate(schema)
    assert any(a.operator == "equals" and a.expected == "ok" for a in suite.tests[0].assertions)


def test_model_redaction_does_not_mutate_original_proposal_input(tmp_path):
    from app.analysis.inputs import sanitize_model_data

    settings = Settings(_env_file=None, local_access_root=tmp_path / "access")
    data = {"headers": {"Authorization": "placeholder-only"}, "body": {"password": "dummy"}}
    cleaned = sanitize_model_data(data, settings)
    assert cleaned["headers"]["Authorization"] == "[REDACTED]"
    assert data["headers"]["Authorization"] == "placeholder-only"
