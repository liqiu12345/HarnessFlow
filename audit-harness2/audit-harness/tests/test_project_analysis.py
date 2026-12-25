"""Model-first onboarding: bounded evidence, validation, confirmation and reuse."""

import copy
import json
import subprocess

import pytest

from app.cli.main import main
from app.core.config import Settings
from app.core.exceptions import InvalidInputError
from app.projects.onboarding import atomic_json
from app.services.preparation_service import PreparationService
from app.services.project_analysis_service import project_materials


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / "backend").mkdir(parents=True)
    (root / "frontend").mkdir()
    (root / "README.md").write_text("Backend: cd backend && uvicorn main:app --port 8123")
    (root / "backend/main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (root / "backend/requirements.txt").write_text("fastapi\nuvicorn\n")
    (root / "frontend/package.json").write_text('{"scripts":{"dev":"vite"}}')
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture
def proposal():
    return {
        "audit_target": "python_backend",
        "backend_directory": "backend",
        "config": {
            "version": 1,
            "dependency": {"type": "python", "manifest": "backend/requirements.txt"},
            "environment": {"mode": "temporary", "provider": "legacy"},
            "startup": {
                "command": "cd backend && python -m uvicorn main:app --host 0.0.0.0 --port 8123",
                "port": 8123,
            },
        },
        "evidence": ["README.md", "backend/main.py", "backend/requirements.txt"],
        "missing": [],
        "explanation": "README declares a Python backend in backend; frontend is excluded.",
    }


class Provider:
    def __init__(self, value):
        self.value, self.calls = value, []

    async def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        return copy.deepcopy(self.value)


@pytest.mark.asyncio
async def test_backend_model_analysis_cache_and_explicit_regeneration(project, proposal, tmp_path):
    provider = Provider(proposal)
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs", llm_model="test")
    service = PreparationService(settings, provider)
    first = await service.generate(project, kind="project")
    assert first["backend_directory"] == "backend"
    assert first["config"]["dependency"]["manifest"] == "backend/requirements.txt"
    assert first["requires_confirmation"]
    assert not (project / ".audit-harness").exists()
    assert (await service.generate(project, kind="project"))["metadata"]["cache_hit"]
    assert len(provider.calls) == 1
    await service.generate(project, kind="project", regenerate=True)
    assert len(provider.calls) == 2
    (project / "README.md").write_text("Changed backend command")
    assert not (await service.generate(project, kind="project"))["metadata"]["cache_hit"]
    assert len(provider.calls) == 3


@pytest.mark.asyncio
async def test_material_boundaries_and_platform_key_redaction(project, proposal, tmp_path):
    (project / "backend/.env").write_text("TOKEN=do-not-read")
    (project / "backend/secrets.py").write_text("TOKEN='do-not-read'")
    (project / "README.md").write_text("a-platform-secret\nOPENAI_API_KEY=project-secret-value\n")
    (project / "backend/link.py").symlink_to(tmp_path / "outside.py")
    (tmp_path / "outside.py").write_text("do-not-read-outside")
    provider = Provider(proposal)
    settings = Settings(
        _env_file=None, workspace_root=tmp_path / "data/jobs", llm_api_key="a-platform-secret"
    )
    await PreparationService(settings, provider).generate(project, kind="project")
    prompt = provider.calls[0]["user_prompt"]
    assert "do-not-read" not in prompt
    assert "a-platform-secret" not in prompt
    assert "project-secret-value" not in prompt
    assert "[REDACTED]" in prompt
    assert len(prompt) < 65000


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["directory", "evidence", "command", "dependency", "frontend"])
async def test_invalid_proposals_never_saved(project, proposal, tmp_path, bad):
    if bad == "directory":
        proposal["backend_directory"] = "../"
    elif bad == "evidence":
        proposal["evidence"] = ["nonexistent.md"]
    elif bad == "command":
        proposal["config"]["startup"]["command"] = "docker run some-image"
    elif bad == "dependency":
        proposal["config"]["dependency"]["manifest"] = "missing.txt"
    else:
        proposal["audit_target"] = "full_stack"
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    with pytest.raises((ValueError, InvalidInputError)):
        await PreparationService(settings, Provider(proposal)).generate(project, kind="project")
    assert not list((tmp_path / "data/project-analysis").glob("*.json"))
    assert not (project / ".audit-harness").exists()


class Client:
    def __init__(self, proposal):
        self.proposal, self.calls = proposal, []

    def register_project(self, repo):
        return {"project_id": "test"}

    def prepare_project(self, project_id, payload):
        self.calls.append(payload)
        return {**copy.deepcopy(self.proposal), "metadata": {"cache_hit": False}}


def prepare_cli(project):
    # Project discovery requires a committed repository.
    for args in (
        ["add", "."],
        ["-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "initial"],
    ):
        subprocess.run(["git", *args], cwd=project, check=True, capture_output=True)
    atomic_json(
        project,
        ".audit-harness/tests/api-acceptance.json",
        {
            "id": "fixed",
            "tests": [
                {
                    "id": "health",
                    "name": "health",
                    "method": "GET",
                    "path": "/health",
                    "expected_status": 200,
                    "category": "happy_path",
                    "assertions": [{"path": "status", "operator": "equals", "expected": "ok"}],
                }
            ],
        },
    )


def test_init_model_candidate_saved_then_reused_without_model(project, proposal, capsys):
    prepare_cli(project)
    client = Client(proposal)
    args = ["init", "--repo", str(project), "--yes", "--no-input", "--json"]
    assert main(args, client) == 0
    path = project / ".audit-harness/project.json"
    saved = path.read_bytes()
    assert json.loads(saved)["startup"]["port"] == 8123
    assert len(client.calls) == 1
    assert main(args, client) == 0
    assert len(client.calls) == 1
    assert path.read_bytes() == saved
    output = capsys.readouterr().err
    assert "不含前端页面验收" in output
    assert proposal["explanation"] not in output
    assert "说明\n  - 以上配置由项目材料推断" in output
    assert "  - 如需调整运行配置" in output


def test_missing_evidence_and_cancel_preserve_existing_config(project, proposal, monkeypatch):
    prepare_cli(project)
    original = {"version": 1, "startup": {"command": "python main.py", "port": 8000}}
    atomic_json(project, ".audit-harness/project.json", original)
    path = project / ".audit-harness/project.json"
    saved = path.read_bytes()
    client = Client(proposal)
    args = ["init", "--repo", str(project), "--analyze-project", "--yes", "--no-input"]
    proposal["missing"] = ["Which backend should be audited?"]
    assert main(args, client) == 2
    assert path.read_bytes() == saved
    proposal["missing"] = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "3")
    assert main(["init", "--repo", str(project), "--analyze-project"], client) == 2
    assert path.read_bytes() == saved


def test_manual_and_explicit_configuration_skip_model(project, proposal):
    prepare_cli(project)
    client = Client(proposal)
    assert (
        main(
            [
                "init",
                "--repo",
                str(project),
                "--manual-config",
                "--startup-command",
                "python app.py",
                "--yes",
                "--no-input",
            ],
            client,
        )
        == 0
    )
    assert client.calls == []


def test_interactive_uncertainties_are_one_explicit_choice(project, proposal, monkeypatch):
    prepare_cli(project)
    proposal["missing"] = ["Runtime compatibility not verified", "Confirm optional dependencies"]
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["1", "1", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert main(["init", "--repo", str(project)], Client(proposal)) == 0
    saved = json.loads((project / ".audit-harness/project.json").read_text())
    assert saved["dependency"]["manifest"] == "backend/requirements.txt"
    assert saved["startup"]["command"].startswith("cd backend &&")


def test_bounded_materials_skip_generated_and_oversized_files(project):
    (project / "node_modules").mkdir()
    (project / "node_modules/package.json").write_text("do-not-read-generated")
    (project / "README-huge.md").write_text("x" * 40000)
    material = project_materials(project)
    assert "README-huge.md" not in material["files"]
    assert not any("node_modules" in n for n in material["tree"])


@pytest.mark.asyncio
async def test_long_display_explanation_keeps_valid_configuration(project, proposal, tmp_path):
    proposal["explanation"] = "项目运行说明。" * 500
    settings = Settings(_env_file=None, workspace_root=tmp_path / "data/jobs")
    result = await PreparationService(settings, Provider(proposal)).generate(
        project, kind="project"
    )
    assert len(result["explanation"]) <= 2000
    assert result["explanation"].endswith("…")
    assert result["config"]["startup"]["port"] == 8123
