"""Run orchestrates preparation, lightweight checks and report display."""

import copy
import json

import pytest

from app.cli.main import main
from app.projects.onboarding import atomic_json, digest, load_config
from app.services.project_analysis_service import project_materials
from tests.test_project_cli import Client, config
from tests.test_project_cli import repo as repo
from tests.test_project_cli import suite as suite


@pytest.fixture(autouse=True)
def available_tools(monkeypatch):
    monkeypatch.setattr(
        "app.cli.project_commands.tool_checks", lambda: {"git": True, "docker": True}
    )


class FlowClient(Client):
    def __init__(self, repo, suite, connection="passed"):
        super().__init__()
        self.repo, self.suite, self.connection = repo, suite, connection
        self.preparations, self.probes, self.reports = [], [], []
        self.suite_requests = []

    def prepare_project(self, project_id, payload):
        self.preparations.append(payload["kind"])
        if payload["kind"] == "suite_from_project":
            self.suite_requests.append(payload.copy())
        if payload["kind"] == "project":
            return {
                "config": {
                    "version": 1,
                    "environment": {"mode": "temporary"},
                    "startup": {"command": "python app.py", "port": 8000},
                },
                "backend_directory": ".",
                "evidence": ["app.py"],
                "missing": [],
                "explanation": "测试模型响应，不发送外部请求",
            }
        document = "# 接口说明\nGET /health，成功返回 status=ok。\n"
        return {
            "suite": copy.deepcopy(self.suite),
            "document_content": document,
            "metadata": {
                "document_digest": digest(document),
                "source_digest": digest(project_materials(self.repo, purpose="acceptance")),
            },
        }

    def _request(self, method, path, payload):
        self.probes.append((method, path, payload))
        return {
            "status": self.connection,
            "status_code": 200 if self.connection == "passed" else 503,
        }

    def get_status(self, audit_id):
        return {"audit_id": audit_id, "status": "passed", "summary": {}}

    def get_report(self, audit_id):
        self.reports.append(audit_id)
        return {
            "audit_id": audit_id,
            "status": "passed",
            "quality": {"gate": {"status": "pass"}},
            "api_validation": {"executed": True, "generated_tests": 1, "passed_tests": 1},
            "report_export": {"markdown": str(self.repo / ".audit-harness/reports/task/report.md")},
        }

    def latest(self, project_id):
        return {"audit_id": "task"}


def run_args(repo, *extra):
    return ["run", "--repo", str(repo), "--yes", "--no-input", *extra]


def test_run_first_use_guides_then_runs_and_displays_report(repo, suite, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return "1"

    monkeypatch.setattr("builtins.input", answer)
    client = FlowClient(repo, suite)
    assert main(["run", "--repo", str(repo)], client) == 0
    assert len(prompts) == 4
    assert client.preparations == ["project", "suite_from_project"]
    assert client.suite_requests[0]["regenerate"] is True
    assert load_config(repo).acceptance.document
    assert len(client.payloads) == 1 and client.reports == ["task"]
    out = capsys.readouterr()
    assert "首次使用" in out.err and "执行前检查通过" in out.err
    assert "交付结论：通过" in out.out
    assert str(repo / ".audit-harness/reports/task/report.md") in out.out
    before = (repo / ".audit-harness/project.json").read_bytes()
    assert main(run_args(repo), client) == 0
    assert client.preparations == ["project", "suite_from_project", "suite_review"]
    assert before == (repo / ".audit-harness/project.json").read_bytes()


def test_run_missing_suite_prepares_without_separate_init(repo, suite):
    config(repo, suite)
    (repo / ".audit-harness/tests/api-acceptance.json").unlink()
    client = FlowClient(repo, suite)
    assert main(run_args(repo, "--generate-from-project", "--detach"), client) == 0
    assert client.preparations == ["suite_from_project"]
    assert client.suite_requests[0]["regenerate"] is True
    assert len(client.payloads) == 1


def test_run_first_use_cancel_does_not_save_or_submit(repo, suite, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1", "1", "1", "2"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    client = FlowClient(repo, suite)
    assert main(["run", "--repo", str(repo)], client) == 2
    assert not (repo / ".audit-harness").exists()
    assert client.payloads == []


def test_run_checks_tools_before_queue_and_init_does_not_require_docker(
    repo, suite, monkeypatch, capsys
):
    config(repo, suite)
    monkeypatch.setattr(
        "app.cli.project_commands.tool_checks", lambda: {"git": True, "docker": False}
    )
    client = FlowClient(repo, suite)
    assert main(run_args(repo, "--detach"), client) == 2
    assert "未找到必要工具：docker" in capsys.readouterr().err
    assert client.payloads == [] and client.preparations == ["suite_review"]
    assert main(["init", "--repo", str(repo), "--yes", "--no-input"], client) == 0


@pytest.mark.parametrize("connection,expected", [("passed", 0), ("failed", 2), ("not_checked", 2)])
def test_run_existing_environment_checks_connection_before_queue(
    repo, suite, monkeypatch, capsys, connection, expected
):
    config(repo, suite)
    value = json.loads((repo / ".audit-harness/project.json").read_text())
    value.pop("startup")
    value["environment"] = {
        "mode": "existing",
        "base_url": "http://127.0.0.1:9876",
        "readiness": {"path": "/health"},
    }
    atomic_json(repo, ".audit-harness/project.json", value)
    monkeypatch.setattr(
        "app.cli.project_commands.tool_checks", lambda: {"git": True, "docker": False}
    )
    client = FlowClient(repo, suite, connection)
    assert main(run_args(repo, "--detach"), client) == expected
    assert len(client.probes) == 1 and client.preparations == ["suite_review"]
    assert len(client.payloads) == (1 if expected == 0 else 0)
    if expected:
        assert "未创建审计任务" in capsys.readouterr().err


def test_run_reuses_validated_inputs_without_calling_standalone_check(repo, suite, monkeypatch):
    config(repo, suite)

    def forbidden(*args):
        pytest.fail("run must reuse validated inputs, not repeat check")

    monkeypatch.setattr("app.cli.project_commands._local_check", forbidden)
    client = FlowClient(repo, suite)
    assert main(run_args(repo, "--detach"), client) == 0
    assert client.probes == [] and client.preparations == ["suite_review"] and client.reports == []


def test_run_invalid_suite_stops_before_queue(repo, suite):
    config(repo, suite)
    (repo / ".audit-harness/tests/api-acceptance.json").write_text("invalid")
    client = FlowClient(repo, suite)
    assert main(run_args(repo, "--detach"), client) == 2
    assert client.payloads == []


def test_check_temporary_connect_does_not_start_services(repo, suite, monkeypatch):
    config(repo, suite)

    def forbidden(*args):
        pytest.fail("Temporary check must stay read-only")

    monkeypatch.setattr("app.cli.service_manager.ensure_client", forbidden)
    assert main(["check", "--repo", str(repo), "--connect"], FlowClient(repo, suite)) == 0


def test_check_existing_connection_failure_returns_nonzero(repo, suite, capsys):
    config(repo, suite)
    assert main(["check", "--repo", str(repo), "--json"], FlowClient(repo, suite)) == 0
    assert json.loads(capsys.readouterr().out)["environment_started"] is False
    client = FlowClient(repo, suite, "failed")
    assert main(run_args(repo, "--base-url", "http://127.0.0.1:9876", "--detach"), client) == 2
    assert main(["check", "--repo", str(repo), "--connect", "--json", "--yes"], client) == 2


def test_report_can_be_read_again_independently(repo, suite, capsys):
    client = FlowClient(repo, suite)
    assert main(["report", "--repo", str(repo)], client) == 0
    assert "详细报告：" in capsys.readouterr().out
    assert client.reports == ["task"] and client.payloads == []


async def test_check_unavailable_credentials_returns_safe_failure(repo, suite, monkeypatch):
    from types import SimpleNamespace

    import app.api.v1.routes.projects as routes
    from app.core.config import Settings
    from app.environments.security import EnvironmentError

    config(repo, suite)
    value = json.loads((repo / ".audit-harness/project.json").read_text())
    value.pop("startup")
    value["environment"] = {
        "mode": "existing",
        "base_url": "http://127.0.0.1:9876",
        "readiness": {"path": "/health"},
        "auth_refs": {"Authorization": "MISSING_CREDENTIAL"},
    }
    atomic_json(repo, ".audit-harness/project.json", value)

    class Projects:
        def __init__(self, *args):
            pass

        async def get(self, *args):
            return SimpleNamespace(last_path=str(repo))

        async def verify_checkout(self, *args):
            pass

    def missing(*args):
        raise EnvironmentError("unavailable-private-detail")

    monkeypatch.setattr(routes, "ProjectService", Projects)
    monkeypatch.setattr("app.environments.security.credentials", missing)
    result = await routes.check_project_connection(
        "project", routes.PreparationRequest(), None, Settings(_env_file=None)
    )
    assert result.data["status"] == "failed"
    assert "private-detail" not in json.dumps(result.data)
