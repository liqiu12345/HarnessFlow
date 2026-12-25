"""Restricted Compose provisioning; only task-owned resources are removed."""

import asyncio
import hashlib
import json
import os
import re
import shlex
import signal
import time
import uuid
from pathlib import Path

import yaml

import docker
from app.core.config import PROJECT_ROOT
from app.environments.security import EnvironmentError, Redactor, credentials, write_private

LABEL = "audit-harness.environment"


def inside(root, path):
    result = (root / path).resolve()
    if not result.is_relative_to(root.resolve()):
        raise EnvironmentError("compose path escapes the task workspace")
    return result


async def command(args, cwd, env, timeout):
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.communicate()
        raise
    if process.returncode:
        # Do not export Compose errors, which can expand secret values.
        raise EnvironmentError("Compose command failed: " + " ".join(args[1:3]))
    return out.decode()


class ComposePolicy:
    TOP = {"services", "volumes", "networks", "name", "version"}
    SERVICE = {
        "image",
        "build",
        "command",
        "entrypoint",
        "working_dir",
        "user",
        "environment",
        "depends_on",
        "healthcheck",
        "volumes",
        "networks",
        "expose",
        "labels",
        "init",
        "stop_grace_period",
        "restart",
        "mem_limit",
        "cpus",
        "cap_drop",
        "security_opt",
        "pids_limit",
        "read_only",
        "tmpfs",
    }

    def __init__(self, settings, workspace, owner):
        self.settings, self.workspace, self.owner = settings, workspace, owner

    def validate(self, payload, *, normalized=False):
        if not isinstance(payload, dict) or set(payload) - self.TOP:
            raise EnvironmentError("unsupported Compose top-level configuration")
        if payload.get("name") and not normalized:
            raise EnvironmentError("Compose project name is assigned by Audit")
        services = payload.get("services")
        if (
            not isinstance(services, dict)
            or not 1 <= len(services) <= self.settings.compose_max_services
        ):
            raise EnvironmentError("invalid Compose service count")
        for name, service in services.items():
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
                raise EnvironmentError("invalid service name")
            if not isinstance(service, dict) or set(service) - self.SERVICE:
                raise EnvironmentError("unsupported or unsafe Compose service field")
            if (
                service.get("image")
                and service["image"] not in self.settings.compose_allowed_images
            ):
                # Build outputs receive a task-specific name, never an arbitrary host image tag.
                if not (
                    normalized
                    and service.get("build")
                    and service["image"] == f"{self.owner}-{name}"
                ):
                    raise EnvironmentError("Compose image is not allowed")
            build = service.get("build")
            if build:
                build = {"context": build} if isinstance(build, str) else dict(build)
                if set(build) - {"context", "dockerfile", "args"}:
                    raise EnvironmentError("unsupported Compose build option")
                context = inside(self.workspace, build.get("context", "."))
                dockerfile = inside(context, build.get("dockerfile", "Dockerfile"))
                if not dockerfile.is_file():
                    raise EnvironmentError("Dockerfile does not exist in task context")
                stages = set()
                text = dockerfile.read_text().replace("\\\n", " ")
                for line in text.splitlines():
                    stripped = line.strip()
                    if stripped.lower().startswith("# syntax="):
                        raise EnvironmentError("custom Dockerfile frontends are not supported")
                    tokens = shlex.split(stripped, comments=True)
                    if not tokens:
                        continue
                    if tokens[0].upper() == "RUN" and any(
                        token.startswith("--network=") and token != "--network=none"
                        for token in tokens
                    ):
                        raise EnvironmentError(
                            "Dockerfile RUN cannot change the build network policy"
                        )
                    if tokens[0].upper() == "FROM":
                        if len(tokens) < 2 or tokens[1].startswith("--"):
                            raise EnvironmentError("unsupported Dockerfile FROM instruction")
                        if (
                            tokens[1] not in self.settings.compose_allowed_images
                            and tokens[1] not in stages
                        ):
                            raise EnvironmentError("Dockerfile base image is not allowed")
                        if len(tokens) == 4 and tokens[2].upper() == "AS":
                            stages.add(tokens[3])
                    if tokens[0].upper() in {"COPY", "ADD"}:
                        for token in tokens:
                            if token.startswith("--from=") and token.split("=", 1)[1] not in stages:
                                raise EnvironmentError(
                                    "external Dockerfile copy sources are not supported"
                                )
                        if tokens[0].upper() == "ADD" and any(
                            "://" in token for token in tokens[1:]
                        ):
                            raise EnvironmentError(
                                "remote Dockerfile ADD sources are not supported"
                            )
                # No custom image tags, host mounts or build secrets. Dockerfile runs only
                # inside Docker; arbitrary untrusted public builds remain out of scope.
                build["context"] = str(context)
                service["build"] = build
                service["image"] = f"{self.owner}-{name}"
            elif not service.get("image"):
                raise EnvironmentError("service requires an allowed image or local build")
            for mount in service.get("volumes", []):
                if isinstance(mount, str):
                    source = mount.split(":")[0]
                    if len(mount.split(":")) < 2 or source not in (payload.get("volumes") or {}):
                        raise EnvironmentError("only declared task volumes may be mounted")
                elif isinstance(mount, dict):
                    if (
                        mount.get("type") != "volume"
                        or mount.get("source") not in (payload.get("volumes") or {})
                        or set(mount) - {"type", "source", "target", "read_only", "volume"}
                    ):
                        raise EnvironmentError("host mounts are not permitted")
                else:
                    raise EnvironmentError("invalid volume mount")
            if service.get("restart", "no") != "no":
                raise EnvironmentError("task services cannot restart indefinitely")
            if service.get("networks") and set(service["networks"]) - {"default"}:
                raise EnvironmentError("only the task default network is supported")
            environment = service.get("environment", {})
            if isinstance(environment, list):
                if any("=" not in x for x in environment):
                    raise EnvironmentError("inherited host environment is not permitted")
            elif not isinstance(environment, dict) or any(v is None for v in environment.values()):
                raise EnvironmentError("explicit environment values are required")
            service["mem_limit"] = self.settings.compose_max_memory
            service["cpus"] = self.settings.compose_max_cpus
            service["pids_limit"] = 256
            service["cap_drop"] = ["NET_RAW", "MKNOD", "SYS_CHROOT", "AUDIT_WRITE", "SETFCAP"]
            service["security_opt"] = ["no-new-privileges:true"]
            service["labels"] = {LABEL: self.owner}
        for name, volume in (payload.get("volumes") or {}).items():
            if volume and set(volume) - ({"labels", "name"} if normalized else set()):
                raise EnvironmentError("external or custom volumes are not supported")
            if normalized and volume and volume.get("name") != f"{self.owner}_{name}":
                raise EnvironmentError("shared volume names are not supported")
        networks = payload.get("networks") or {}
        if set(networks) - {"default"}:
            raise EnvironmentError("external or custom networks are not supported")
        default = networks.get("default") or {}
        if set(default) - ({"name", "labels", "internal", "ipam"} if normalized else {"internal"}):
            raise EnvironmentError("unsupported task network configuration")
        if default.get("ipam"):
            raise EnvironmentError("custom network IP allocation is not supported")
        if normalized and default.get("name") not in {None, f"{self.owner}_default"}:
            raise EnvironmentError("shared network names are not supported")
        payload["name"] = self.owner
        payload["networks"] = {"default": {"internal": True, "labels": {LABEL: self.owner}}}
        for name in payload.get("volumes", {}):
            payload["volumes"][name] = {"labels": {LABEL: self.owner}}
        return payload


class ComposeEnvironment:
    def __init__(self, settings):
        self.settings = settings

    async def execute(
        self,
        *,
        environment,
        suite,
        workspace,
        audit_input,
        audit_id,
        snapshot,
        llm_policy,
        env_files=None,
        llm_adapters=None,
        trusted_attempt=None,
    ):
        from app.security.evidence import EvidenceStore
        from app.security.files import SecurityError

        attempt = trusted_attempt or EvidenceStore(self.settings).start(
            audit_id, suite.model_dump(mode="json"), snapshot, "temporary"
        )
        suite = attempt.suite()
        started = time.monotonic()
        owner = "audit-" + uuid.uuid4().hex[:24]
        settings = self.settings
        compose = environment.compose
        client = None
        output = None
        redactor = Redactor()
        evidence = {
            "mode": "temporary",
            "provider": "compose",
            "owner": owner,
            "preparation": "failed",
            "stage": "configuration",
            "api_executed": False,
            "resources": [],
            "cleanup": {"status": "not_started"},
            "code_snapshot": snapshot,
        }
        final = audit_input / f"{owner}.compose.json"
        raw = audit_input / f"{owner}.source.json"
        empty_env = audit_input / f"{owner}.env"
        manifest = audit_input / "environment-resources.json"
        write_private(manifest, {"audit_id": audit_id, "owner": owner, "status": "preparing"})
        external_files = []
        try:
            config = compose.content
            if compose.file:
                path = inside(workspace, compose.file)
                if not path.is_file() or path.stat().st_size > 1_000_000:
                    raise EnvironmentError("Compose file is missing or exceeds size limit")
                config = yaml.safe_load(path.read_text())
            config = json.loads(json.dumps(config))
            if not isinstance(config, dict):
                raise EnvironmentError("Compose source must be an object")
            # Collect explicit environment values for output redaction before any command runs.
            for service in (config.get("services") or {}).values():
                values = service.get("environment") or {}
                if isinstance(values, dict):
                    redactor.values.update(str(v) for v in values.values() if v)
            refs = credentials(compose.credential_refs, settings.environment_allowed_credentials)
            headers = credentials(environment.auth_refs, settings.environment_allowed_credentials)
            redactor.values.update(refs.values())
            redactor.values.update(headers.values())
            policy = ComposePolicy(settings, workspace, owner)
            policy.validate(config)
            # The second pass receives normalized project/name and generated local build tags.
            config.pop("name", None)
            write_private(raw, config)
            empty_env.write_text("")
            process_env = {
                k: v
                for k, v in os.environ.items()
                if k in {"PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"}
            }
            process_env.update(refs)
            prefix = [
                "docker",
                "compose",
                "--project-name",
                owner,
                "--project-directory",
                str(workspace),
                "--env-file",
                str(empty_env),
            ]
            evidence["compose_version"] = (
                await command(
                    ["docker", "compose", "version", "--short"], workspace, process_env, 10
                )
            ).strip()
            normalized = json.loads(
                await command(
                    prefix + ["-f", str(raw), "config", "--format", "json"],
                    workspace,
                    process_env,
                    20,
                )
            )
            normalized = policy.validate(normalized, normalized=True)
            if compose.target_service not in normalized["services"]:
                raise EnvironmentError("target service does not exist")
            if set(compose.init_services) - set(normalized["services"]):
                raise EnvironmentError("initialization service does not exist")
            # Every dependency must have a healthcheck or a completion contract.
            for name, svc in normalized["services"].items():
                if name != compose.target_service and name not in compose.init_services:
                    if not svc.get("healthcheck") or svc["healthcheck"].get("disable"):
                        raise EnvironmentError("dependency requires an enabled healthcheck")
                if svc.get("build"):
                    for path in Path(svc["build"]["context"]).rglob("*"):
                        if path.is_symlink() and not path.resolve().is_relative_to(
                            workspace.resolve()
                        ):
                            raise EnvironmentError("build context contains an escaping symlink")
            for svc in normalized["services"].values():
                values = svc.get("environment") or {}
                if isinstance(values, dict):
                    redactor.values.update(str(v) for v in values.values() if v)
            for service in normalized["services"].values():
                if service.get("build"):
                    service["build"]["network"] = "none"
            target_config = normalized["services"][compose.target_service]
            dependencies = target_config.setdefault("depends_on", {})
            if isinstance(dependencies, list):
                dependencies = {name: {} for name in dependencies}
                target_config["depends_on"] = dependencies
            for name in normalized["services"]:
                if name != compose.target_service:
                    dependencies[name] = {
                        "condition": "service_completed_successfully"
                        if name in compose.init_services
                        else "service_healthy",
                        "required": True,
                    }
            evidence["initialization"] = {
                "services": compose.init_services,
                "completion_required": True,
            }
            sidecars = attempt.directory / "sidecars"
            sidecars.mkdir(mode=0o700, exist_ok=True)
            if llm_policy == "mock":
                from app.mock_llm.env_detector import build_mock_llm_environment

                mock_name = "audit-model-mock"
                if mock_name in normalized["services"]:
                    raise EnvironmentError("reserved model Mock service name")
                mock_input = sidecars / "mock-input"
                mock_input.mkdir(mode=0o700, exist_ok=True)
                mock_output = sidecars / "mock-output"
                mock_output.mkdir(mode=0o700, exist_ok=True)
                import shutil

                shutil.copyfile(
                    audit_input / "llm_mock_rules.json", mock_input / "llm_mock_rules.json"
                )
                overrides = build_mock_llm_environment(
                    workspace,
                    port=settings.mock_llm_port,
                    env_files=env_files,
                    llm_adapters=llm_adapters,
                )
                overrides = {k: v.replace("127.0.0.1", mock_name) for k, v in overrides.items()}
                current = target_config.get("environment") or {}
                if isinstance(current, list):
                    current = dict(x.split("=", 1) for x in current)
                target_config["environment"] = {**current, **overrides}
                normalized["services"][mock_name] = {
                    "image": settings.compose_executor_image,
                    "command": [
                        "python",
                        "-m",
                        "app.mock_llm.gateway",
                        "--host",
                        "0.0.0.0",
                        "--port",
                        str(settings.mock_llm_port),
                        "--config",
                        "/audit-input/llm_mock_rules.json",
                        "--trace",
                        "/workspace/.audit-llm-call-traces.jsonl",
                    ],
                    "working_dir": "/opt/audit-harness",
                    "user": f"{os.getuid()}:{os.getgid()}",
                    "environment": {"PYTHONPATH": "/opt/audit-harness"},
                    "volumes": [
                        {
                            "type": "bind",
                            "source": str(PROJECT_ROOT / "app"),
                            "target": "/opt/audit-harness/app",
                            "read_only": True,
                        },
                        {
                            "type": "bind",
                            "source": str(mock_input.resolve()),
                            "target": "/audit-input",
                            "read_only": True,
                        },
                        {
                            "type": "bind",
                            "source": str(mock_output.resolve()),
                            "target": "/workspace",
                        },
                    ],
                    "healthcheck": {
                        "test": [
                            "CMD",
                            "python",
                            "-c",
                            f"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{settings.mock_llm_port}/health')",
                        ],
                        "interval": "1s",
                        "timeout": "2s",
                        "retries": 20,
                    },
                    "labels": {LABEL: owner},
                    "mem_limit": settings.compose_max_memory,
                    "cpus": settings.compose_max_cpus,
                    "pids_limit": 256,
                    "cap_drop": ["ALL"],
                    "security_opt": ["no-new-privileges:true"],
                }
                dependencies[mock_name] = {"condition": "service_healthy", "required": True}
                evidence["mock"] = {
                    "status": "injected",
                    "service": mock_name,
                    "target_service": compose.target_service,
                    "environment_names": sorted(overrides),
                }
            if compose.external_dependencies:
                normalized["networks"]["audit-egress"] = {
                    "internal": False,
                    "labels": {LABEL: owner},
                }
                for dependency in compose.external_dependencies:
                    name = "audit-external-" + dependency.name
                    target_key = f"{dependency.host}:{dependency.port}"
                    if target_key not in settings.compose_allowed_external_targets:
                        raise EnvironmentError("external dependency target is not allowed")
                    if (
                        not settings.compose_allowed_external_networks
                        or name in normalized["services"]
                    ):
                        raise EnvironmentError(
                            "external dependency needs an allowed network and unique name"
                        )
                    proxy_input = sidecars / name
                    proxy_input.mkdir(mode=0o700, exist_ok=True)
                    config_file = proxy_input / f"{owner}.{name}.json"
                    external_files.append(config_file)
                    write_private(
                        config_file,
                        {
                            "host": dependency.host,
                            "port": dependency.port,
                            "networks": settings.compose_allowed_external_networks,
                        },
                    )
                    normalized["services"][name] = {
                        "image": settings.compose_executor_image,
                        "command": [
                            "python",
                            "-m",
                            "app.environments.tcp_gateway",
                            "--config",
                            f"/audit-input/{config_file.name}",
                        ],
                        "working_dir": "/opt/audit-harness",
                        "user": f"{os.getuid()}:{os.getgid()}",
                        "environment": {"PYTHONPATH": "/opt/audit-harness"},
                        "volumes": [
                            {
                                "type": "bind",
                                "source": str(PROJECT_ROOT / "app"),
                                "target": "/opt/audit-harness/app",
                                "read_only": True,
                            },
                            {
                                "type": "bind",
                                "source": str(proxy_input.resolve()),
                                "target": "/audit-input",
                                "read_only": True,
                            },
                        ],
                        "networks": ["default", "audit-egress"],
                        "healthcheck": {
                            "test": [
                                "CMD",
                                "python",
                                "-m",
                                "app.environments.tcp_gateway",
                                "--config",
                                f"/audit-input/{config_file.name}",
                                "--check",
                            ],
                            "interval": "1s",
                            "timeout": "6s",
                            "retries": 10,
                        },
                        "labels": {LABEL: owner},
                        "mem_limit": settings.compose_max_memory,
                        "cpus": settings.compose_max_cpus,
                        "pids_limit": 256,
                        "cap_drop": ["ALL"],
                        "security_opt": ["no-new-privileges:true"],
                    }
                    dependencies[name] = {"condition": "service_healthy", "required": True}
                evidence["external_dependencies"] = [
                    dict(d.model_dump(), owner="project", proxy_service="audit-external-" + d.name)
                    for d in compose.external_dependencies
                ]
            for service_config in normalized["services"].values():
                service_config.setdefault("labels", {})["audit-harness.audit-id"] = audit_id
            from app.execution.context import labels as execution_labels

            for config in normalized["services"].values():
                config.setdefault("labels", {}).update(execution_labels())
            for kind in ("networks", "volumes"):
                for resource_config in normalized.get(kind, {}).values():
                    resource_config.setdefault("labels", {}).update(execution_labels())
                    resource_config["labels"]["audit-harness.audit-id"] = audit_id
                    if kind == "volumes" and environment.data.cleanup in {"retain", "manual"}:
                        resource_config["labels"]["audit-harness.retain"] = "true"
            write_private(final, normalized)
            evidence["config_digest"] = hashlib.sha256(final.read_bytes()).hexdigest()
            evidence["configuration"] = redactor.clean(normalized)
            client = await asyncio.to_thread(docker.from_env)
            evidence["docker_version"] = (await asyncio.to_thread(client.version)).get("Version")
            run = prefix + ["-f", str(final)]
            evidence["stage"] = "startup"
            await command(
                run
                + [
                    "up",
                    "-d",
                    "--build",
                    "--wait",
                    "--wait-timeout",
                    str(settings.service_startup_timeout_seconds),
                    compose.target_service,
                ],
                workspace,
                process_env,
                settings.default_timeout_seconds,
            )
            containers = await asyncio.to_thread(
                client.containers.list, all=True, filters={"label": f"{LABEL}={owner}"}
            )
            for c in containers:
                evidence["resources"].append(
                    {
                        "type": "container",
                        "id": c.id,
                        "image_id": c.image.id,
                        "image_tags": c.image.tags,
                        "status": c.status,
                    }
                )
            evidence["stage"] = "readiness"
            target = f"http://{compose.target_service}:{compose.port}"
            worker_env = environment.model_dump(mode="json")
            worker_env.update(
                mode="existing", provider="legacy", compose=None, base_url=target, auth_refs={}
            )
            evidence["executor_image"] = settings.compose_executor_image
            output = await attempt.run_container(
                client,
                network=f"{owner}_default",
                environment=worker_env,
                headers=headers,
                llm_policy=llm_policy,
                timeout_seconds=max(
                    1, settings.default_timeout_seconds - (time.monotonic() - started)
                ),
            )
            evidence.update(
                {
                    k: v
                    for k, v in output["environment"].items()
                    if k
                    in {
                        "preparation",
                        "stage",
                        "api_executed",
                        "readiness",
                        "error",
                        "model_usage",
                        "facts",
                    }
                }
            )
            trace = sidecars / "mock-output" / ".audit-llm-call-traces.jsonl"
            if evidence.get("mock"):
                evidence["mock"]["observed_calls"] = (
                    len(trace.read_text().splitlines()) if trace.exists() else 0
                )
            evidence["base_url"] = target
            evidence["executor"] = "task-network-container"
            target_built = bool(normalized["services"][compose.target_service].get("build"))
            evidence["deployment"] = {
                "status": "built_from_snapshot" if target_built else "unknown",
                "source": "local_build" if target_built else "prebuilt_image",
            }
        except Exception as exc:
            evidence["error"] = (
                str(exc)
                if isinstance(exc, (EnvironmentError, SecurityError))
                else type(exc).__name__
            )
            if isinstance(exc, SecurityError):
                evidence["evidence_invalid"] = True
        finally:
            cleanup = {"status": "passed", "deleted": [], "retained": [], "errors": []}
            if client is not None:
                # Enumerate by unguessable ownership label even when up only partially succeeded.
                try:
                    for c in await asyncio.to_thread(
                        client.containers.list, all=True, filters={"label": f"{LABEL}={owner}"}
                    ):
                        try:
                            state = getattr(c, "attrs", {}).get("State", {})
                            evidence.setdefault("service_states", []).append(
                                {
                                    "id": c.id,
                                    "service": getattr(c, "labels", {}).get(
                                        "com.docker.compose.service", "executor"
                                    ),
                                    "status": state.get("Status"),
                                    "exit_code": state.get("ExitCode"),
                                    "health": state.get("Health", {}).get("Status"),
                                    "logs": redactor.clean(
                                        (await asyncio.to_thread(c.logs, tail=50)).decode(
                                            errors="replace"
                                        )
                                    )
                                    if hasattr(c, "logs")
                                    else "",
                                }
                            )
                        except Exception:
                            evidence.setdefault("diagnostic_errors", []).append(c.id)
                        try:
                            await asyncio.to_thread(c.remove, force=True, v=True)
                            cleanup["deleted"].append({"type": "container", "id": c.id})
                        except Exception:
                            cleanup["errors"].append({"type": "container", "id": c.id})
                    for kind in ("networks", "volumes"):
                        manager = getattr(client, kind)
                        for item in await asyncio.to_thread(
                            manager.list, filters={"label": f"{LABEL}={owner}"}
                        ):
                            if (
                                kind == "volumes"
                                and (item.attrs.get("Labels") or {}).get("audit-harness.retain")
                                == "true"
                            ):
                                cleanup["retained"].append({"type": kind, "id": item.name})
                                continue
                            try:
                                await asyncio.to_thread(item.remove)
                                cleanup["deleted"].append({"type": kind, "id": item.id})
                            except Exception:
                                cleanup["errors"].append({"type": kind, "id": item.id})
                    # Local build tags belong to this attempt and are not shared cache identities.
                    for image in await asyncio.to_thread(client.images.list):
                        for tag in image.tags:
                            if tag.startswith(owner + "-"):
                                try:
                                    await asyncio.to_thread(client.images.remove, tag)
                                except Exception:
                                    cleanup["errors"].append({"type": "image", "id": tag})
                except Exception:
                    cleanup["errors"].append({"type": "discovery", "id": owner})
                client.close()
            cleanup["status"] = "failed" if cleanup["errors"] else "passed"
            cleanup["retained"].extend(evidence.get("external_dependencies", []))
            evidence["cleanup"] = cleanup
            write_private(
                manifest,
                {
                    "audit_id": audit_id,
                    "owner": owner,
                    "resources": evidence["resources"],
                    "cleanup": cleanup,
                    "status": "completed",
                },
            )
            for file in (final, raw, empty_env, *external_files):
                file.unlink(missing_ok=True)
        if evidence.get("mock"):
            from app.security.artifacts import export_mock_trace

            evidence["mock"]["observed_calls"] = export_mock_trace(
                settings,
                attempt,
                attempt.directory / "sidecars/mock-output/.audit-llm-call-traces.jsonl",
            )
        if "facts" not in evidence:
            from app.schemas.execution_facts import ExecutionFacts, FailureCode

            evidence["facts"] = ExecutionFacts(
                phase=evidence["stage"], error_code=FailureCode.UNKNOWN
            ).model_dump(mode="json")
        evidence["duration_ms"] = int((time.monotonic() - started) * 1000)
        payload = redactor.clean(
            {"environment": evidence, "result": output.get("result") if output else None}
        )
        if not evidence.get("evidence_invalid"):
            attempt.finish(payload)
        return {
            **payload,
            "trusted_evidence": {
                "reference": attempt.reference,
                "state": "invalid" if evidence.get("evidence_invalid") else "verified",
            },
        }
