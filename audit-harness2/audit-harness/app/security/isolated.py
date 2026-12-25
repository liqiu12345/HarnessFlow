"""Single-application startup with no project access to the HTTP executor or results."""

import asyncio
import os
import shlex
import shutil
import time
import uuid

import docker
from app.mock_llm.env_detector import build_mock_llm_environment
from app.schemas.environment import EnvironmentInput, Probe
from app.schemas.execution_facts import ExecutionFacts, FailureCode, read_facts
from app.security.files import SecurityError, private_directory


class IsolatedApplication:
    def __init__(self, settings):
        self.settings = settings

    async def execute(
        self,
        *,
        audit_id,
        workspace,
        audit_input,
        startup_command,
        service_port,
        setup_commands,
        image,
        llm_policy,
        env_files,
        llm_adapters,
        timeout_seconds,
        startup_timeout_seconds,
        attempt,
        live_recovery_enabled=True,
    ):
        started = time.monotonic()
        owner = "audit-" + uuid.uuid4().hex[:24]
        client = None
        containers = []
        network = None
        payload = None
        evidence = {
            "mode": "temporary",
            "provider": "legacy",
            "owner": owner,
            "preparation": "failed",
            "stage": "startup",
            "api_executed": False,
            "resources": [],
            "deployment": {"status": "runtime_from_snapshot"},
            "cleanup": {"status": "not_started"},
        }
        from app.execution.context import labels as execution_labels

        labels = {
            **execution_labels(),
            "audit-harness.environment": owner,
            "audit-harness.audit-id": audit_id,
            "audit-harness.attempt-id": attempt.reference["attempt_id"],
        }
        try:
            client = await asyncio.to_thread(docker.from_env)
            network = await asyncio.to_thread(
                client.networks.create, owner + "_default", internal=True, labels=labels
            )
            environment = {
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": "/tmp",
                "PYTHONPATH": "/workspace",
            }
            if llm_policy == "mock":
                inputs = private_directory(attempt.directory / "sidecars" / "mock-input")
                outputs = private_directory(attempt.directory / "sidecars" / "mock-output")
                shutil.copyfile(audit_input / "llm_mock_rules.json", inputs / "llm_mock_rules.json")
                from app.core.config import PROJECT_ROOT

                mock = await asyncio.to_thread(
                    client.containers.create,
                    image=self.settings.compose_executor_image,
                    command=[
                        "python",
                        "-I",
                        "-c",
                        "import sys;sys.path.insert(0,'/opt/audit-harness');"
                        "from app.mock_llm.gateway import main;main()",
                        "--host",
                        "0.0.0.0",
                        "--port",
                        str(self.settings.mock_llm_port),
                        "--config",
                        "/mock-input/llm_mock_rules.json",
                        "--trace",
                        "/mock-output/traces.jsonl",
                    ],
                    name=owner + "-mock",
                    network=network.name,
                    working_dir="/opt/audit-harness",
                    user=f"{os.getuid()}:{os.getgid()}",
                    read_only=True,
                    tmpfs={"/tmp": "rw,size=64m"},
                    volumes={
                        str(PROJECT_ROOT / "app"): {"bind": "/opt/audit-harness/app", "mode": "ro"},
                        str(inputs): {"bind": "/mock-input", "mode": "ro"},
                        str(outputs): {"bind": "/mock-output", "mode": "rw"},
                    },
                    labels=labels,
                    cap_drop=["ALL"],
                    security_opt=["no-new-privileges:true"],
                    mem_limit=self.settings.sandbox_memory,
                    pids_limit=128,
                    detach=True,
                )
                containers.append(mock)
                await asyncio.to_thread(mock.start)
                environment.update(
                    {
                        k: v.replace("127.0.0.1", mock.name)
                        for k, v in build_mock_llm_environment(
                            workspace,
                            port=self.settings.mock_llm_port,
                            env_files=env_files,
                            llm_adapters=llm_adapters,
                        ).items()
                    }
                )
                evidence["mock"] = {"status": "injected", "target": mock.name}
            setup = "".join("bash -lc " + shlex.quote(c) + " || exit $?; " for c in setup_commands)
            command = (
                "set -e; mkdir /workspace/project; cp -R /source/. /workspace/project/; "
                "cd /workspace/project; " + setup + "exec bash -lc " + shlex.quote(startup_command)
            )
            app = await asyncio.to_thread(
                client.containers.create,
                image=image,
                command=["bash", "-lc", command],
                name=owner + "-app",
                network=network.name,
                working_dir="/workspace",
                user=f"{os.getuid()}:{os.getgid()}",
                read_only=True,
                tmpfs={
                    "/workspace": "rw,exec,nosuid,nodev,mode=1777,size=512m",
                    "/tmp": "rw,nosuid,nodev,mode=1777,size=128m",
                },
                volumes={str(workspace.resolve()): {"bind": "/source", "mode": "ro"}},
                labels=labels,
                environment=environment,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit=self.settings.sandbox_memory,
                nano_cpus=int(self.settings.sandbox_cpus * 1e9),
                pids_limit=256,
                detach=True,
            )
            containers.append(app)
            await asyncio.to_thread(app.start)
            suite = attempt.suite()
            health = next(
                (t for t in suite.tests if t.method == "GET" and "{{" not in t.path), None
            )
            probe = Probe(
                path=health.path if health else "/",
                expected_status=health.expected_status if health else 200,
                timeout_seconds=startup_timeout_seconds,
            )
            env = EnvironmentInput(
                mode="existing",
                base_url=f"http://{app.name}:{service_port}",
                readiness=probe,
                data={
                    "access": "dedicated",
                    "namespace": attempt.reference["attempt_id"],
                    "cleanup": "retain",
                    "reason": "application runtime is destroyed after acceptance",
                },
                model_usage="mock" if llm_policy == "mock" else "unknown",
            )
            from app.services.recovery_actions import RecoveryPolicy

            payload = await attempt.run_container(
                client,
                network=network.name,
                environment=env.model_dump(mode="json"),
                headers={},
                llm_policy=llm_policy,
                recovery_budget=RecoveryPolicy.live_retry_budget(
                    self.settings,
                    mode="temporary",
                    provider="legacy",
                    setup_commands=setup_commands,
                    tests=suite.tests,
                )
                if live_recovery_enabled
                else 0,
                timeout_seconds=max(1, timeout_seconds - (time.monotonic() - started)),
            )
            evidence.update(
                {
                    k: v
                    for k, v in payload["environment"].items()
                    if k
                    in {
                        "preparation",
                        "api_executed",
                        "stage",
                        "readiness",
                        "error",
                        "timed_out",
                        "facts",
                        "recovery",
                    }
                }
            )
            await asyncio.to_thread(app.reload)
            facts = read_facts(evidence) or ExecutionFacts(phase=evidence["stage"])
            facts.application_state = (
                "running" if app.attrs.get("State", {}).get("Running") else "exited"
            )
            if facts.application_state == "exited" and evidence.get("preparation") != "passed":
                facts.service_state = "exited"
                facts.error_code = FailureCode.APPLICATION_EXITED
                evidence["error"] = "application exited before readiness"
            evidence["facts"] = facts.model_dump(mode="json")
            evidence["base_url"] = env.base_url
        except Exception as exc:
            evidence["error"] = str(exc) if isinstance(exc, SecurityError) else type(exc).__name__
            if isinstance(exc, SecurityError):
                evidence["evidence_invalid"] = True
        finally:
            cleanup = {"status": "passed", "deleted": [], "errors": []}
            for container in reversed(containers):
                evidence["resources"].append({"id": container.id, "type": "container"})
                try:
                    await asyncio.to_thread(container.remove, force=True, v=True)
                    cleanup["deleted"].append(container.id)
                except Exception:
                    cleanup["errors"].append(container.id)
            if network:
                try:
                    await asyncio.to_thread(network.remove)
                    cleanup["deleted"].append(network.id)
                except Exception:
                    cleanup["errors"].append(network.id)
            if cleanup["errors"]:
                cleanup["status"] = "failed"
            evidence["cleanup"] = cleanup
            if client:
                client.close()
        if "facts" not in evidence:
            evidence["facts"] = ExecutionFacts(
                phase=evidence["stage"], error_code=FailureCode.UNKNOWN
            ).model_dump(mode="json")
        if evidence.get("mock"):
            from app.security.artifacts import export_mock_trace

            evidence["mock"]["observed_calls"] = export_mock_trace(
                self.settings, attempt, attempt.directory / "sidecars/mock-output/traces.jsonl"
            )
        output = {"environment": evidence, "result": payload.get("result") if payload else None}
        if not evidence.get("evidence_invalid"):
            attempt.finish(output)
        return {
            **output,
            "trusted_evidence": {
                "reference": attempt.reference,
                "state": "invalid" if evidence.get("evidence_invalid") else "verified",
            },
        }
