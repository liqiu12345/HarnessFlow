import pytest

from app.core.config import Settings
from app.core.exceptions import SandboxError
from app.runners.docker_runner import DockerSandboxRunner


def test_docker_runner_uses_configured_docker_api_timeout(monkeypatch):
    captured = {}

    def fake_from_env(*, timeout):
        captured["timeout"] = timeout
        raise RuntimeError("stop before docker access")

    monkeypatch.setattr("app.runners.docker_runner.docker.from_env", fake_from_env)
    settings = Settings(docker_api_timeout_seconds=123)
    runner = DockerSandboxRunner(settings)

    try:
        runner._create_client()
    except RuntimeError:
        pass

    assert captured["timeout"] == 123


def test_setup_script_runs_commands_in_order_and_exits_on_failure():
    runner = DockerSandboxRunner(Settings())

    script = runner._build_setup_script(
        [
            "cd backend && alembic upgrade head",
            "python seed.py",
        ]
    )

    assert "AUDIT_SETUP_START index=1" in script
    assert "bash -lc 'cd backend && alembic upgrade head'" in script
    assert "AUDIT_SETUP_FAILED index=1" in script
    assert "exit $SETUP_RESULT" in script
    assert "AUDIT_SETUP_START index=2" in script


def test_project_checks_cannot_mount_platform_or_controller_input(tmp_path):
    runner = DockerSandboxRunner(Settings())
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    volumes = runner._build_container_volumes(workspace_path=workspace, audit_input_path=None)
    assert volumes == {str(workspace.resolve()): {"bind": "/workspace", "mode": "rw"}}
    with pytest.raises(SandboxError):
        runner._build_container_volumes(workspace_path=workspace, audit_input_path=tmp_path)


async def test_project_checks_override_image_pythonpath(tmp_path, monkeypatch):
    from types import SimpleNamespace

    captured = {}

    class Container:
        id = "check"

        def start(self):
            pass

        def wait(self):
            return {"StatusCode": 0}

        def logs(self, **kwargs):
            return b""

        def remove(self, **kwargs):
            pass

    def create(**kwargs):
        captured.update(kwargs)
        return Container()

    client = SimpleNamespace(
        images=SimpleNamespace(get=lambda image: None),
        containers=SimpleNamespace(create=create),
        close=lambda: None,
    )
    runner = DockerSandboxRunner(Settings(_env_file=None))
    monkeypatch.setattr(runner, "_create_client", lambda: client)
    result = await runner._run_container(
        audit_id="audit",
        step_id="step",
        workspace_path=tmp_path,
        audit_input_path=None,
        command="pytest",
        image="test",
        timeout_seconds=1,
    )
    assert result["exit_code"] == 0
    assert captured["environment"]["PYTHONPATH"] == "/workspace"
    assert captured["volumes"] == {str(tmp_path.resolve()): {"bind": "/workspace", "mode": "rw"}}
