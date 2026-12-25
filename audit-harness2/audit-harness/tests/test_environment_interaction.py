"""Choose ownership before startup analysis; switch environments without changing suites."""

import json

import pytest

from app.cli.main import main
from app.projects.onboarding import atomic_json, load_config
from tests.test_project_cli import config
from tests.test_project_cli import repo as repo
from tests.test_project_cli import suite as suite
from tests.test_run_flow import FlowClient


@pytest.fixture(autouse=True)
def tools(monkeypatch):
    monkeypatch.setattr(
        "app.cli.project_commands.tool_checks", lambda: {"git": True, "docker": True}
    )


def answers(monkeypatch, values):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    iterator = iter(values)
    monkeypatch.setattr("builtins.input", lambda _: next(iterator))


def test_first_existing_environment_skips_startup_analysis_but_can_generate_suite(
    repo, suite, monkeypatch
):
    answers(monkeypatch, ["2", "http://127.0.0.1:9876", "", "1", "1", "1"])
    client = FlowClient(repo, suite)
    assert main(["run", "--repo", str(repo), "--detach"], client) == 0
    assert client.preparations == ["suite_from_project"]
    assert len(client.probes) == 1 and len(client.payloads) == 1
    saved = load_config(repo)
    assert saved.environment.mode == "existing"
    assert saved.environment.readiness.path == "/health"
    assert saved.startup is None and not saved.setup_commands


def test_switch_existing_suite_to_existing_service_then_reuse_without_questions(
    repo, suite, monkeypatch, capsys
):
    config(repo, suite)
    suite_path = repo / ".audit-harness/tests/api-acceptance.json"
    original_suite = suite_path.read_bytes()
    answers(monkeypatch, ["2", "http://127.0.0.1:9876", "/", "1", "1"])
    client = FlowClient(repo, suite)
    from unittest.mock import Mock

    client.prepare_project = Mock(wraps=client.prepare_project)
    assert main(["run", "--change-environment", "--repo", str(repo), "--detach"], client) == 0
    review = client.prepare_project.call_args.args[1]
    assert review["environment"]["mode"] == "existing" and review["regenerate"] is True
    assert client.preparations == ["suite_review"]
    assert load_config(repo).environment.readiness.path == "/"
    assert original_suite == suite_path.read_bytes()
    assert "已有服务由你负责启停" in capsys.readouterr().err
    assert main(["run", "--repo", str(repo), "--yes", "--no-input", "--detach"], client) == 0
    assert client.preparations == ["suite_review", "suite_review"]
    assert "--change-environment" in capsys.readouterr().err


def test_cancel_environment_switch_preserves_all_files(repo, suite, monkeypatch):
    config(repo, suite)
    original = (repo / ".audit-harness/project.json").read_bytes()
    answers(monkeypatch, ["2", "http://127.0.0.1:9876", "", "1", "2"])
    client = FlowClient(repo, suite)
    assert main(["init", "--change-environment", "--repo", str(repo)], client) == 2
    assert original == (repo / ".audit-harness/project.json").read_bytes()
    assert not client.payloads and client.preparations == []


def test_switch_existing_to_temporary_reanalyzes_only_runtime(repo, suite, monkeypatch):
    config(repo, suite)
    value = json.loads((repo / ".audit-harness/project.json").read_text())
    value.pop("startup")
    value["environment"] = {
        "mode": "existing",
        "base_url": "http://127.0.0.1:9876",
        "readiness": {"path": "/"},
    }
    atomic_json(repo, ".audit-harness/project.json", value)
    before = (repo / ".audit-harness/tests/api-acceptance.json").read_bytes()
    answers(monkeypatch, ["1", "1", "1"])
    client = FlowClient(repo, suite)
    assert main(["init", "--change-environment", "--repo", str(repo)], client) == 0
    saved = load_config(repo)
    assert saved.environment.mode == "temporary" and saved.startup.command == "python app.py"
    assert client.preparations == ["project"]
    assert before == (repo / ".audit-harness/tests/api-acceptance.json").read_bytes()


def test_noninteractive_switch_requires_explicit_environment(repo, suite):
    config(repo, suite)
    client = FlowClient(repo, suite)
    assert (
        main(["run", "--change-environment", "--repo", str(repo), "--yes", "--no-input"], client)
        == 2
    )
    assert not client.payloads and not client.preparations


def test_explicit_existing_environment_does_not_run_startup_model(repo, suite):
    atomic_json(repo, ".audit-harness/tests/api-acceptance.json", suite)
    client = FlowClient(repo, suite)
    assert (
        main(
            [
                "init",
                "--repo",
                str(repo),
                "--environment",
                "existing",
                "--base-url",
                "http://127.0.0.1:9876",
                "--analyze-project",
                "--yes",
                "--no-input",
            ],
            client,
        )
        == 0
    )
    assert client.preparations == [] and load_config(repo).startup is None


@pytest.mark.parametrize("same_target", [True, False])
def test_environment_change_preserves_auth_only_for_same_target(repo, suite, same_target):
    config(repo, suite)
    value = json.loads((repo / ".audit-harness/project.json").read_text())
    value.pop("startup")
    value["environment"] = {
        "mode": "existing",
        "base_url": "http://127.0.0.1:9876",
        "readiness": {"path": "/", "expected_status": 204},
        "auth_refs": {"Authorization": "TEST_AUTH_REF"},
    }
    atomic_json(repo, ".audit-harness/project.json", value)
    target = "http://127.0.0.1:9876" if same_target else "http://127.0.0.1:9877"
    assert (
        main(
            ["init", "--repo", str(repo), "--base-url", target, "--yes", "--no-input"],
            FlowClient(repo, suite),
        )
        == 0
    )
    environment = load_config(repo).environment
    assert environment.auth_refs == ({"Authorization": "TEST_AUTH_REF"} if same_target else {})
    assert environment.readiness.path == ("/" if same_target else "/health")


async def test_unauthorized_connection_names_platform_settings(repo, suite, monkeypatch):
    from types import SimpleNamespace

    import httpx

    import app.api.v1.routes.projects as routes
    from app.core.config import Settings
    from app.environments.security import TargetPolicyError

    config(repo, suite)
    value = json.loads((repo / ".audit-harness/project.json").read_text())
    value.pop("startup")
    value["environment"] = {
        "mode": "existing",
        "base_url": "http://127.0.0.1:9876",
        "readiness": {"path": "/health"},
    }
    atomic_json(repo, ".audit-harness/project.json", value)

    class Projects:
        def __init__(self, *args):
            pass

        async def get(self, *args):
            return SimpleNamespace(last_path=str(repo))

        async def verify_checkout(self, *args):
            pass

    def reject(request):
        raise TargetPolicyError("target authorization rejected", request=request)

    monkeypatch.setattr(routes, "ProjectService", Projects)
    monkeypatch.setattr(
        "app.environments.security.TargetTransport", lambda *a, **kw: httpx.MockTransport(reject)
    )
    result = await routes.check_project_connection(
        "project", routes.PreparationRequest(), None, Settings(_env_file=None)
    )
    assert result.data["status"] == "failed"
    assert "ENVIRONMENT_ALLOWED_TARGETS" in result.data["reason"]

@pytest.mark.asyncio
async def test_review_cache_follows_selected_environment(repo, suite, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.config import Settings
    from app.schemas.environment import EnvironmentInput
    from app.services.preparation_service import PreparationService

    config(repo, suite)
    review = AsyncMock(side_effect=lambda *a, **kw: {"status": "completed", "suggestions": []})
    monkeypatch.setattr("app.analysis.suite_review.review_suite", review)
    service = PreparationService(Settings(workspace_root=tmp_path / "audits"))
    temporary = EnvironmentInput(mode="temporary")
    existing = EnvironmentInput(mode="existing", base_url="http://localhost:8912", readiness={})
    for environment, hit in [(temporary, False), (existing, False), (existing, True)]:
        result = await service.generate(repo, kind="suite_review", environment=environment)
        assert result["metadata"]["cache_hit"] is hit
    assert review.await_count == 2
    assert review.call_args.kwargs["context"]["environment"]["mode"] == "existing"
