"""Docker-based sandbox runner.

The runner executes project checks and API acceptance tests in isolated Docker
containers. Service dependencies are provisioned exclusively through Compose.
"""

import asyncio
import logging
import os
import shlex
import time
from pathlib import Path
from typing import Any

from docker.errors import DockerException, ImageNotFound
from requests.exceptions import RequestException

import docker
from app.core.config import Settings
from app.core.error_codes import ErrorCode
from app.core.exceptions import SandboxError
from app.runners.sandbox_runner import SandboxRunner


class DockerSandboxRunner(SandboxRunner):
    """SandboxRunner implementation backed by local Docker."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _create_client(self):
        """Create a Docker client with the configured API timeout."""
        return docker.from_env(timeout=self.settings.docker_api_timeout_seconds)

    async def run_command(
        self,
        *,
        audit_id: str,
        step_id: str,
        workspace_path: Path,
        command: str,
        image: str,
        timeout_seconds: int,
        audit_input_path: Path | None = None,
    ) -> dict[str, Any]:
        """Run a simple check command inside a sandbox container."""
        import shutil
        import tempfile

        from app.security.files import SecurityError

        if audit_input_path is not None:
            raise SecurityError("project checks cannot mount controller input")
        from app.execution.context import job_directory
        from app.security.files import private_directory

        scratch_root = private_directory(job_directory(self.settings, audit_id) / "scratch")
        scratch = Path(tempfile.mkdtemp(prefix="check-", dir=scratch_root))
        copied = scratch / "workspace"
        try:
            await asyncio.to_thread(
                shutil.copytree,
                workspace_path,
                copied,
                symlinks=True,
                ignore=shutil.ignore_patterns(".git"),
            )
            return await self._run_container(
                audit_id=audit_id,
                step_id=step_id,
                workspace_path=copied,
                audit_input_path=None,
                command=command,
                image=image,
                timeout_seconds=timeout_seconds,
            )
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    async def run_acceptance(
        self,
        *,
        audit_id: str,
        step_id: str,
        workspace_path: Path,
        audit_input_path: Path,
        startup_command: str,
        service_port: int,
        llm_policy: str,
        env_files: list[str],
        llm_adapters: list[dict[str, Any]],
        setup_commands: list[str],
        image: str,
        timeout_seconds: int,
        startup_timeout_seconds: int,
        trusted_attempt=None,
        live_recovery_enabled: bool = True,
    ) -> dict[str, Any]:
        """Start the application separately from the protected HTTP executor."""
        from app.security.isolated import IsolatedApplication

        if trusted_attempt is None:
            raise SandboxError("trusted execution attempt is required")
        output = await IsolatedApplication(self.settings).execute(
            audit_id=audit_id,
            workspace=workspace_path,
            audit_input=audit_input_path,
            startup_command=startup_command,
            service_port=service_port,
            setup_commands=setup_commands,
            image=image,
            llm_policy=llm_policy,
            env_files=env_files,
            llm_adapters=llm_adapters,
            timeout_seconds=timeout_seconds,
            startup_timeout_seconds=startup_timeout_seconds,
            attempt=trusted_attempt,
            live_recovery_enabled=live_recovery_enabled,
        )
        passed = (
            bool(output.get("result"))
            and output["result"]["failed"] == 0
            and output["environment"]["cleanup"]["status"] == "passed"
        )
        return {
            "exit_code": 0 if passed else 1,
            "stdout": "",
            "stderr": output["environment"].get("error", ""),
            "duration_ms": 0,
            "metadata": {
                "environment": output["environment"],
                "trusted_evidence": output["trusted_evidence"],
            },
        }

    async def _run_container(
        self,
        *,
        audit_id: str,
        step_id: str,
        workspace_path: Path,
        audit_input_path: Path | None,
        command: str,
        image: str,
        timeout_seconds: int,
        environment: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create, run, collect logs from, and remove one sandbox container."""
        logger = logging.getLogger("audit_harness.sandbox")
        started = time.monotonic()
        container = None
        timed_out = False
        try:
            logger.info(
                "SANDBOX_START | audit_id=%s | step_id=%s | image=%s "
                "| network=%s | memory=%s | cpus=%s",
                audit_id,
                step_id,
                image,
                self.settings.sandbox_network,
                self.settings.sandbox_memory,
                self.settings.sandbox_cpus,
            )
            client = await asyncio.to_thread(self._create_client)
            await asyncio.to_thread(client.images.get, image)
            volumes = self._build_container_volumes(
                workspace_path=workspace_path,
                audit_input_path=audit_input_path,
            )
            container_kwargs = {
                "image": image,
                "command": ["bash", "-lc", command],
                "name": f"audit-{audit_id[:8]}-{step_id[:8]}",
                "working_dir": "/workspace",
                "volumes": volumes,
                "mem_limit": self.settings.sandbox_memory,
                "nano_cpus": int(self.settings.sandbox_cpus * 1_000_000_000),
                "user": f"{os.getuid()}:{os.getgid()}",
                "read_only": True,
                "tmpfs": {"/tmp": "rw,nosuid,nodev,mode=1777,size=128m"},
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "pids_limit": 256,
                "environment": {
                    "CI": "true",
                    **(environment or {}),
                    # Project tests must import their own modules, not the copy
                    # of Audit baked into the shared execution image.
                    "PYTHONPATH": "/workspace",
                },
                "labels": {
                    **__import__("app.execution.context", fromlist=["labels"]).labels(),
                    "audit-harness.managed": "true",
                    "audit-harness.audit-id": audit_id,
                    "audit-harness.step-id": step_id,
                },
                "detach": True,
            }
            container_kwargs["network_mode"] = "none"
            container = await asyncio.to_thread(
                client.containers.create,
                **container_kwargs,
            )
            container_id = container.id
            await asyncio.to_thread(container.start)
            try:
                wait_result = await asyncio.wait_for(
                    asyncio.to_thread(container.wait),
                    timeout=timeout_seconds,
                )
                exit_code = int(wait_result.get("StatusCode", 1))
            except TimeoutError:
                # Timeout is represented as exit code 124, matching common shell
                # timeout conventions and simplifying downstream classification.
                timed_out = True
                exit_code = 124
                await asyncio.to_thread(container.kill)

            stdout = (
                await asyncio.to_thread(
                    container.logs,
                    stdout=True,
                    stderr=False,
                )
            ).decode("utf-8", errors="replace")
            stderr = (
                await asyncio.to_thread(
                    container.logs,
                    stdout=False,
                    stderr=True,
                )
            ).decode("utf-8", errors="replace")
            result = {
                "container_id": container_id,
                "image": image,
                "command": command,
                "exit_code": exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "timed_out": timed_out,
            }
            logger.info(
                "SANDBOX_DONE | audit_id=%s | step_id=%s | container_id=%s "
                "| exit_code=%s | timed_out=%s | cost=%sms",
                audit_id,
                step_id,
                container_id,
                exit_code,
                timed_out,
                result["duration_ms"],
            )
            return result
        except ImageNotFound as exc:
            logger.exception(
                "SANDBOX_IMAGE_NOT_FOUND | audit_id=%s | step_id=%s | image=%s",
                audit_id,
                step_id,
                image,
            )
            raise SandboxError(
                f"sandbox image not found: {image}",
                error=ErrorCode.SANDBOX_IMAGE_NOT_FOUND,
                context={"audit_id": audit_id, "step_id": step_id, "image": image},
            ) from exc
        except (DockerException, RequestException, OSError) as exc:
            logger.exception(
                "SANDBOX_ERROR | audit_id=%s | step_id=%s | image=%s",
                audit_id,
                step_id,
                image,
            )
            raise SandboxError(
                f"Docker operation failed: {exc}",
                error=ErrorCode.DOCKER_UNAVAILABLE,
                context={
                    "audit_id": audit_id,
                    "step_id": step_id,
                    "image": image,
                    "docker_api_timeout_seconds": (self.settings.docker_api_timeout_seconds),
                    "error_type": exc.__class__.__name__,
                },
            ) from exc
        finally:
            # The command container is best-effort cleanup. Failure to remove
            # them should not hide the actual audit result.
            if container is not None:
                try:
                    await asyncio.to_thread(container.remove, force=True)
                except DockerException:
                    pass

    def _build_container_volumes(
        self,
        *,
        workspace_path: Path,
        audit_input_path: Path | None,
    ) -> dict[str, dict[str, str]]:
        """Project checks receive only their disposable source copy."""
        if audit_input_path is not None:
            raise SandboxError("project checks cannot mount controller input")
        return {str(workspace_path.resolve()): {"bind": "/workspace", "mode": "rw"}}

    def _build_setup_script(self, setup_commands: list[str]) -> str:
        """Build setup command shell snippets with visible lifecycle markers."""
        if not setup_commands:
            return ""
        parts = []
        for index, setup_command in enumerate(setup_commands, start=1):
            quoted_command = shlex.quote(setup_command)
            parts.append(
                f"echo AUDIT_SETUP_START index={index}; "
                f"bash -lc {quoted_command}; "
                "SETUP_RESULT=$?; "
                "if [ $SETUP_RESULT -ne 0 ]; then "
                f"echo AUDIT_SETUP_FAILED index={index} exit_code=$SETUP_RESULT; "
                "exit $SETUP_RESULT; "
                "fi; "
                f"echo AUDIT_SETUP_DONE index={index}; "
            )
        return "".join(parts)
