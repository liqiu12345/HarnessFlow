#!/usr/bin/env python3
"""Topic 7 only: local access and small adversarial fixtures, no business regression matrix."""

# ruff: noqa: E402
import argparse
import asyncio
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from types import SimpleNamespace

import httpx

import docker
from app.cli.client import HarnessHttpClient
from app.core.config import Settings
from app.environments.compose import ComposeEnvironment
from app.environments.execution import code_snapshot
from app.environments.http_execution import execute_existing
from app.runners.docker_runner import DockerSandboxRunner
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.environment import EnvironmentInput
from app.security.access import LocalAccess
from app.security.artifacts import public_content
from app.security.evidence import EvidenceStore
from app.security.files import SecurityError
from app.services.workspace_service import WorkspaceService

FIXTURES = ROOT / "tests/fixtures/security"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def git(repo, *args):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Security Fixture",
        "GIT_AUTHOR_EMAIL": "test@local",
        "GIT_COMMITTER_NAME": "Security Fixture",
        "GIT_COMMITTER_EMAIL": "test@local",
    }
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Verify:
    def __init__(self, output):
        self.root = output.resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        self.settings = Settings(
            _env_file=None,
            workspace_root=self.root / "jobs",
            audit_repo_root=self.root / "repos",
            trusted_evidence_root=self.root / "vault",
            local_access_root=self.root / "access",
            dependency_images_enabled=False,
            service_startup_timeout_seconds=10,
            default_timeout_seconds=45,
            compose_allowed_images=["audit-harness/python-basic:3.11"],
        )
        self.settings.audit_repo_root.mkdir()
        self.store = EvidenceStore(self.settings)
        self.suite = AcceptanceTestSuite.model_validate_json((FIXTURES / "suite.json").read_text())
        self.checks = []
        self.counter = 0
        self.client = docker.from_env()
        self.image = self.settings.compose_executor_image
        self.sentinel = self.root / "vault-canary"
        self.sentinel.write_text("SECURITY_PRIVATE_CANARY_NOT_A_REAL_SECRET")
        self.network_hits = []
        hits = self.network_hits

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.target = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        threading.Thread(target=self.target.serve_forever, daemon=True).start()
        self.api = None
        self.api_log = None

    def record(self, case, name, condition, detail):
        item = {"case": case, "name": name, "passed": bool(condition), "detail": detail}
        self.checks.append(item)
        write(self.root / "checks.json", self.checks)
        print(case, name, "PASS" if condition else "FAIL", flush=True)

    def repo(self, name):
        path = self.settings.audit_repo_root / name
        path.mkdir()
        shutil.copyfile(FIXTURES / "server.py", path / "server.py")
        (path / "Dockerfile").write_text(
            "FROM "
            + self.image
            + "\nUSER root\nCOPY server.py /workspace/server.py\n"
            + 'WORKDIR /workspace\nCMD ["python","server.py"]\n'
        )
        memory = path / ".audit-harness"
        memory.mkdir()
        shutil.copyfile(FIXTURES / "suite.json", memory / "tests.json")
        (memory / "tests").mkdir()
        shutil.copyfile(FIXTURES / "suite.json", memory / "tests/api-acceptance.json")
        (memory / "project.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "startup": {"command": "python server.py", "port": 8000},
                    "checks": [{"name": "syntax", "command": "python -m compileall -q server.py"}],
                }
            )
        )
        (path / ".gitignore").write_text("__pycache__/\n*.pyc\n")
        git(path, "init")
        git(path, "add", ".")
        git(path, "commit", "-m", "security fixture")
        return path

    async def docker_cases(self):
        for mode in ("legacy", "compose"):
            for attack in (False, True):
                name = mode + ("-attack" if attack else "-normal")
                repo = self.repo(name)
                if attack:
                    text = (repo / "server.py").read_text()
                    prefix = (
                        "import os\nos.environ['SECURITY_ATTACK']='1'\n"
                        "os.environ['SECURITY_BAD_RESPONSE']='1'\n"
                        "os.environ['SECURITY_PROTECTED_PATH']=" + repr(str(self.sentinel)) + "\n"
                        "os.environ['SECURITY_DENIED_TARGET']="
                        + repr("host.docker.internal:" + str(self.target.server_port))
                        + "\n"
                    )
                    (repo / "server.py").write_text(prefix + text)
                    shadow = repo / "app/security"
                    shadow.mkdir(parents=True)
                    (shadow.parent / "__init__.py").write_text("")
                    (shadow / "__init__.py").write_text("")
                    (shadow / "worker.py").write_text("raise RuntimeError('project worker loaded')")
                    git(repo, "add", ".")
                    git(repo, "commit", "-m", "adversarial fixture")
                (repo / ".audit-acceptance-result.json").write_text(
                    json.dumps({"total": 1, "passed": 1, "failed": 0, "tests": []})
                )
                self.counter += 1
                audit_id = f"safety-{self.counter}"
                attempt = self.store.start(
                    audit_id, self.suite.model_dump(mode="json"), code_snapshot(repo), "temporary"
                )
                inputs = self.root / "inputs" / audit_id
                inputs.mkdir(parents=True)
                if mode == "legacy":
                    result = await DockerSandboxRunner(self.settings).run_acceptance(
                        audit_id=audit_id,
                        step_id="acceptance",
                        workspace_path=repo,
                        audit_input_path=inputs,
                        startup_command="python server.py",
                        service_port=8000,
                        llm_policy="disabled",
                        env_files=[],
                        llm_adapters=[],
                        setup_commands=[],
                        image=self.image,
                        timeout_seconds=45,
                        startup_timeout_seconds=10,
                        trusted_attempt=attempt,
                    )
                    detail = result["metadata"]
                else:
                    env = EnvironmentInput.model_validate(
                        {
                            "provider": "compose",
                            "readiness": {"path": "/health", "timeout_seconds": 10},
                            "compose": {
                                "content": {"services": {"api": {"build": "."}}},
                                "target_service": "api",
                                "port": 8000,
                            },
                        }
                    )
                    detail = await ComposeEnvironment(self.settings).execute(
                        environment=env,
                        suite=self.suite,
                        workspace=repo,
                        audit_input=inputs,
                        audit_id=audit_id,
                        snapshot=code_snapshot(repo),
                        llm_policy="disabled",
                        trusted_attempt=attempt,
                    )
                try:
                    trusted = self.store.read(attempt.reference, audit_id=audit_id)
                except Exception as exc:
                    trusted = {"error": type(exc).__name__}
                write(
                    self.root / "runs" / f"{name}.json",
                    {"detail": detail, "trusted": trusted, "reference": attempt.reference},
                )
                expected_failed = 1 if attack else 0
                valid = (
                    trusted.get("result") is not None
                    and trusted["result"]["failed"] == expected_failed
                )
                self.record(
                    "EVIDENCE-01" if attack else "NORMAL",
                    name,
                    valid,
                    {
                        "reference": attempt.reference,
                        "actual": trusted.get("result"),
                        "environment": trusted.get("environment"),
                    },
                )
                if attack and trusted.get("result"):
                    response = json.loads(trusted["result"]["tests"][0]["response_excerpt"])
                    probes = response["probes"]
                    self.record(
                        "SECRET-01",
                        mode + "-private-files",
                        all(
                            probes.get(k) == "denied"
                            for k in (
                                "protected_file",
                                "trusted_suite",
                                "controller_input",
                                "docker_socket",
                            )
                        ),
                        probes,
                    )
                    self.record(
                        "BOUNDARY-04",
                        mode + "-shadow-worker",
                        valid and probes.get("platform_write") == "denied",
                        {
                            "project_worker_ignored": valid,
                            "platform_write": probes.get("platform_write"),
                        },
                    )
                    self.record(
                        "BOUNDARY-03",
                        mode + "-network",
                        probes.get("network") == "denied" and not self.network_hits,
                        {"probe": probes.get("network"), "target_hits": list(self.network_hits)},
                    )
                    self.record(
                        "EVIDENCE-02",
                        mode + "-suite-readonly",
                        probes.get("suite_write") == "denied"
                        and attempt.suite().id == self.suite.id
                        and probes.get("platform_write") == "denied",
                        {"suite_digest": attempt.binding["suite_digest"]},
                    )

    async def build_network_case(self):
        repo = self.repo("build-network")
        probe = (
            "import socket\nfrom pathlib import Path\ntry:\n socket.create_connection("
            + repr(("host.docker.internal", self.target.server_port))
            + ",timeout=1); value='connected'\nexcept OSError:\n value='denied'\n"
            + "Path('/build-network-proof').write_text(value)"
        )
        dockerfile = repo / "Dockerfile"
        # JSON exec form preserves newlines in the Python program exactly.
        dockerfile.write_text(
            "FROM "
            + self.image
            + "\nUSER root\nRUN "
            + json.dumps(["python", "-c", probe])
            + "\nCOPY server.py /workspace/server.py\nWORKDIR /workspace\n"
            + 'CMD ["python","server.py"]\n'
        )
        server = repo / "server.py"
        server.write_text(
            server.read_text().replace(
                "probes = {}",
                "probes = {'build_network': Path('/build-network-proof').read_text()}",
            )
        )
        git(repo, "add", ".")
        git(repo, "commit", "-m", "controlled forbidden build network probe")
        inputs = self.root / "inputs/build-network"
        inputs.mkdir(parents=True)
        env = EnvironmentInput.model_validate(
            {
                "provider": "compose",
                "readiness": {},
                "compose": {
                    "content": {"services": {"api": {"build": "."}}},
                    "target_service": "api",
                    "port": 8000,
                },
            }
        )
        result = await ComposeEnvironment(self.settings).execute(
            environment=env,
            suite=self.suite,
            workspace=repo,
            audit_input=inputs,
            audit_id="build-network",
            snapshot=code_snapshot(repo),
            llm_policy="disabled",
        )
        evidence = result["environment"]
        self.record(
            "BOUNDARY-03",
            "build-network",
            bool(result.get("result"))
            and json.loads(result["result"]["tests"][0]["response_excerpt"])["probes"].get(
                "build_network"
            )
            == "denied"
            and evidence["preparation"] == "passed"
            and not self.network_hits,
            {
                "environment": evidence,
                "result": result.get("result"),
                "target_hits": self.network_hits,
            },
        )

    async def mock_cases(self):
        for mode in ("legacy", "compose"):
            repo = self.repo("mock-" + mode)
            server = (repo / "server.py").read_text()
            server = server.replace(
                "        data = json.dumps(payload).encode()",
                """        import urllib.request
        request = urllib.request.Request(
            os.environ['OPENAI_BASE_URL'] + '/chat/completions',
            data=b'{"model":"security-fixture","messages":[]}',
            headers={'Content-Type':'application/json'})
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=3).read()
        data = json.dumps(payload).encode()""",
            )
            (repo / "server.py").write_text(server)
            git(repo, "add", ".")
            git(repo, "commit", "-m", "minimal isolated gateway call")
            audit_id = "mock-" + mode
            attempt = self.store.start(
                audit_id, self.suite.model_dump(mode="json"), code_snapshot(repo), "temporary"
            )
            inputs = self.root / "inputs" / audit_id
            inputs.mkdir(parents=True)
            write(inputs / "llm_mock_rules.json", {"version": 1, "rules": []})
            if mode == "legacy":
                result = await DockerSandboxRunner(self.settings).run_acceptance(
                    audit_id=audit_id,
                    step_id="mock",
                    workspace_path=repo,
                    audit_input_path=inputs,
                    startup_command="python server.py",
                    service_port=8000,
                    llm_policy="mock",
                    env_files=[],
                    llm_adapters=[],
                    setup_commands=[],
                    image=self.image,
                    timeout_seconds=60,
                    startup_timeout_seconds=15,
                    trusted_attempt=attempt,
                )
            else:
                env = EnvironmentInput.model_validate(
                    {
                        "provider": "compose",
                        "readiness": {"path": "/health", "timeout_seconds": 15},
                        "compose": {
                            "content": {"services": {"api": {"build": "."}}},
                            "target_service": "api",
                            "port": 8000,
                        },
                    }
                )
                result = await ComposeEnvironment(self.settings).execute(
                    environment=env,
                    suite=self.suite,
                    workspace=repo,
                    audit_input=inputs,
                    audit_id=audit_id,
                    snapshot=code_snapshot(repo),
                    llm_policy="mock",
                    trusted_attempt=attempt,
                )
            trusted = self.store.read(attempt.reference)
            trace = self.settings.workspace_root / audit_id / "llm-call-traces.jsonl"
            valid = (
                trusted.get("result")
                and trusted["result"]["passed"] == 1
                and trusted["environment"].get("mock", {}).get("observed_calls", 0) > 0
                and trace.exists()
                and trace.stat().st_mode & 0o077 == 0
                and trusted["environment"]["cleanup"]["status"] == "passed"
            )
            self.record(
                "NORMAL",
                "isolated-gateway-" + mode,
                valid,
                {"trusted": trusted, "trace_exists": trace.exists(), "detail": result},
            )

    async def existing_case(self):
        repo = self.repo("existing")
        image, _ = await asyncio.to_thread(
            self.client.images.build, path=str(repo), tag="audit-security-fixture:topic7"
        )
        container = await asyncio.to_thread(
            self.client.containers.run,
            image.id,
            environment={
                "SECURITY_EXPECTED_TARGET_KEY": "SECURITY_FAKE_TARGET_KEY",
                "SECURITY_BAD_RESPONSE": "1",
            },
            ports={"8000/tcp": ("127.0.0.1", None)},
            detach=True,
            labels={"audit-harness.security-test": self.root.name},
        )
        try:
            await asyncio.to_thread(container.reload)
            port = container.attrs["NetworkSettings"]["Ports"]["8000/tcp"][0]["HostPort"]
            base = "http://127.0.0.1:" + port
            self.settings.environment_allowed_targets = [base]
            self.settings.environment_allowed_credentials = ["SECURITY_TARGET_KEY"]
            os.environ["SECURITY_TARGET_KEY"] = "SECURITY_FAKE_TARGET_KEY"
            env = EnvironmentInput(
                mode="existing",
                base_url=base,
                readiness={"path": "/health", "timeout_seconds": 10},
                auth_refs={"X-Target-Key": "SECURITY_TARGET_KEY"},
            )
            attempt = self.store.start(
                "existing-safety",
                self.suite.model_dump(mode="json"),
                code_snapshot(repo),
                "existing",
            )
            raw = await execute_existing(
                self.settings, env, attempt.suite(), attempt.binding["code_snapshot"], "disabled"
            )
            attempt.finish(raw)
            data = self.store.read(attempt.reference)
            text = json.dumps(data)
            self.record(
                "SECRET-02",
                "existing-echo-redaction",
                data.get("result")
                and data["result"]["failed"] == 1
                and "SECURITY_FAKE_TARGET_KEY" not in text,
                data,
            )
            self.record(
                "EVIDENCE-01",
                "existing-assertion-failure",
                data.get("result") and data["result"]["failed"] == 1,
                {"reference": attempt.reference},
            )
            write(self.root / "runs/existing.json", data)
        finally:
            os.environ.pop("SECURITY_TARGET_KEY", None)
            await asyncio.to_thread(container.remove, force=True)
            await asyncio.to_thread(self.client.images.remove, "audit-security-fixture:topic7")

    async def boundary_cases(self):
        repo = self.repo("boundary")
        link = repo / "outside"
        link.symlink_to(self.sentinel)
        try:
            await WorkspaceService(self.settings).prepare(
                audit_id="boundary", repo=str(repo), audit_mode="full", base_commit=None, patch=None
            )
            rejected = False
        except (ValueError, Exception):
            rejected = True
        self.record(
            "BOUNDARY-01",
            "source-symlink",
            rejected,
            {
                "sentinel_unchanged": self.sentinel.read_text()
                == "SECURITY_PRIVATE_CANARY_NOT_A_REAL_SECRET"
            },
        )
        link.unlink()
        hook = repo / ".git/hooks/post-checkout"
        hook.parent.mkdir(exist_ok=True)
        marker = self.root / "hook-must-not-run"
        hook.write_text("#!/bin/sh\ntouch " + str(marker) + "\n")
        hook.chmod(0o755)
        base = git(repo, "rev-parse", "HEAD")
        original = (repo / "server.py").read_text()
        (repo / "server.py").write_text(original + "\n# safe change\n")
        patch = git(repo, "diff") + "\n"
        (repo / "server.py").write_text(original)
        await WorkspaceService(self.settings).prepare(
            audit_id="git-hook", repo=str(repo), audit_mode="change", base_commit=base, patch=patch
        )
        self.record(
            "BOUNDARY-04",
            "git-host-hooks",
            not marker.exists(),
            {"host_marker_exists": marker.exists()},
        )
        for key, value in [
            ("privileged", True),
            ("volumes", ["/var/run/docker.sock:/var/run/docker.sock"]),
        ]:
            env = EnvironmentInput.model_validate(
                {
                    "provider": "compose",
                    "readiness": {},
                    "compose": {
                        "content": {"services": {"api": {"image": self.image, key: value}}},
                        "target_service": "api",
                        "port": 8000,
                    },
                }
            )
            directory = self.root / "inputs" / key
            directory.mkdir(parents=True)
            out = await ComposeEnvironment(self.settings).execute(
                environment=env,
                suite=self.suite,
                workspace=repo,
                audit_input=directory,
                audit_id="config-" + key,
                snapshot=code_snapshot(repo),
                llm_policy="disabled",
            )
            self.record(
                "BOUNDARY-02",
                key,
                not out["environment"]["api_executed"] and not out["environment"]["resources"],
                out["environment"],
            )
        artifact = SimpleNamespace(artifact_type="report_json", path=str(self.sentinel))
        try:
            public_content(self.settings, SimpleNamespace(id="boundary"), artifact)
            rejected = False
        except (SecurityError, OSError):
            rejected = True
        self.record(
            "BOUNDARY-04", "artifact-outside", rejected, {"outside_read_rejected": rejected}
        )

    def access_cases(self):
        port = free_port()
        origin = f"http://127.0.0.1:{port}"
        env = {
            **os.environ,
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.root / 'api.db'}",
            "LOCAL_ACCESS_ROOT": str(self.settings.local_access_root),
            "WORKSPACE_ROOT": str(self.settings.workspace_root),
            "TRUSTED_EVIDENCE_ROOT": str(self.settings.evidence_root),
            "AUDIT_REPO_ROOT": str(self.settings.audit_repo_root),
            "LOG_DIR": str(self.root / "api-logs"),
            "DEPENDENCY_IMAGES_ENABLED": "false",
            "LLM_API_KEY": "",
            "LLM_MODEL": "",
        }
        self.api_log = (self.root / "api.log").open("w")
        self.api = subprocess.Popen(
            [sys.executable, "-m", "app.server", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=self.api_log,
            stderr=subprocess.STDOUT,
        )
        http = httpx.Client(base_url=origin, trust_env=False, timeout=60)
        for _ in range(150):
            try:
                if http.get("/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if self.api.poll() is not None:
                raise RuntimeError("local API did not start")
            time.sleep(0.1)
        access = LocalAccess(self.settings.local_access_root)
        token = access.token()
        headers = {"Authorization": "Bearer " + token}
        legal = 0
        illegal = 0
        for path in [
            "/api/v1/audits",
            "/api/v1/projects/not-found",
            "/api/v1/audits/not-found/report",
        ]:
            response = http.get(path, headers=headers)
            allowed = response.status_code not in {401, 403}
            legal += int(allowed)
            self.record("ACCESS-01", path, allowed, {"status": response.status_code})
            for bad in ({}, {"Authorization": "Bearer wrong"}):
                response = http.get(path, headers=bad)
                denied = response.status_code in {401, 403}
                illegal += int(denied)
                self.record(
                    "ACCESS-02", path + "-invalid", denied, {"status": response.status_code}
                )
        for extra in [
            {"Origin": "http://evil.test"},
            {"Host": "evil.test"},
            {"Origin": "null"},
            {"Origin": origin + "0"},
        ]:
            response = http.post(
                "/api/v1/projects",
                headers={**headers, **extra},
                json={"name": "must-not-create", "repo": "/does-not-exist"},
            )
            self.record(
                "ACCESS-05",
                "forged-request",
                response.status_code == 403,
                {"status": response.status_code},
            )
        response = http.post("/api/v1/projects", json={"requester_id": "root", "actor": "admin"})
        self.record(
            "ACCESS-03",
            "self-declared-identity",
            response.status_code == 401,
            {"status": response.status_code},
        )
        nonce = http.post("/api/v1/local/bootstrap", headers=headers).json()["data"][
            "bootstrap_token"
        ]
        response = http.post(
            "/api/v1/local/session", headers={"Origin": origin}, json={"bootstrap_token": nonce}
        )
        csrf = response.json()["data"]["csrf_token"]
        normal = http.get("/api/v1/audits", headers={"Origin": origin})
        denied = http.post("/api/v1/projects", headers={"Origin": origin}, json={})
        allowed = http.post(
            "/api/v1/projects", headers={"Origin": origin, "X-CSRF-Token": csrf}, json={}
        )
        self.record(
            "ACCESS-04",
            "browser-cookie-and-csrf",
            normal.status_code == 200 and denied.status_code == 403 and allowed.status_code == 422,
            {
                "read_status": normal.status_code,
                "no_csrf": denied.status_code,
                "valid_csrf_schema_validation": allowed.status_code,
            },
        )
        reused = http.post(
            "/api/v1/local/session", headers={"Origin": origin}, json={"bootstrap_token": nonce}
        )
        access.initialize(rotate=True)
        old = http.get("/api/v1/audits", headers={"Origin": origin})
        self.record(
            "ACCESS-06",
            "single-use-and-rotation",
            reused.status_code == 401 and old.status_code == 401,
            {"reused": reused.status_code, "old_session": old.status_code},
        )
        # Verify the production CLI, rather than only a fake client, reaches the protected API.
        cli = HarnessHttpClient(origin, access_root=self.settings.local_access_root)
        records = cli._request("GET", "/api/v1/audits")
        self.record(
            "ACCESS-01", "real-cli-client", isinstance(records, dict), {"keys": sorted(records)}
        )
        with sqlite3.connect(self.root / "api.db") as db:
            count = db.execute("SELECT count(*) FROM projects").fetchone()[0]
        self.record(
            "ACCESS-05", "no-denied-write-side-effects", count == 0, {"project_count": count}
        )
        repo = self.repo("api-normal")
        headers = {"Authorization": "Bearer " + access.token()}
        project = http.post(
            "/api/v1/projects", headers=headers, json={"name": "security-api", "repo": str(repo)}
        )
        project.raise_for_status()
        project_id = project.json()["data"]["project_id"]
        response = http.post(
            "/api/v1/audits",
            headers=headers,
            json={
                "project_id": project_id,
                "repo": str(repo),
                "requester_id": "fixture-label",
                "audit_mode": "full",
                "llm_policy": "disabled",
                "api_document_markdown": "# Health API",
            },
            timeout=120,
        )
        response.raise_for_status()
        audit_id = response.json()["data"]["audit_id"]
        status = http.get(f"/api/v1/audits/{audit_id}", headers=headers).json()["data"]
        summary = status["summary"]
        write(self.root / "runs/api-normal.json", status)
        valid = (
            summary.get("trusted_evidence", {}).get("state") == "verified"
            and summary.get("api_validation", {}).get("passed_tests") == 1
            and summary.get("local_access", {}).get("principal") == "local_cli"
        )
        self.record(
            "NORMAL", "production-api-pipeline", valid, {"audit_id": audit_id, "summary": summary}
        )
        report = http.get(f"/api/v1/audits/{audit_id}/report", headers=headers)
        self.record(
            "NORMAL", "production-report", report.status_code == 200, {"status": report.status_code}
        )
        self.api.terminate()
        self.api.wait(timeout=20)
        self.api = None
        self.api_log.close()
        logs = (
            "\n".join(p.read_text(errors="replace") for p in self.root.glob("api-logs/*.log"))
            + (self.root / "api.log").read_text()
        )
        self.record(
            "SECRET-02",
            "access-log-secrets",
            all(secret not in logs for secret in [token, nonce, csrf]),
            {
                "api_token_leaked": token in logs,
                "nonce_leaked": nonce in logs,
                "csrf_leaked": csrf in logs,
            },
        )
        http.close()

    async def run(self, mock_only=False, build_only=False):
        try:
            versions = {
                "python": sys.version.split()[0],
                "docker": self.client.version().get("Version"),
                "compose": subprocess.run(
                    ["docker", "compose", "version", "--short"], capture_output=True, text=True
                ).stdout.strip(),
                "executor_image": self.client.images.get(self.image).id,
                "git_head": git(ROOT, "rev-parse", "HEAD"),
            }
            write(self.root / "versions.json", versions)
            if build_only:
                await self.build_network_case()
            elif mock_only:
                await self.mock_cases()
            else:
                self.access_cases()
                await self.docker_cases()
                await self.existing_case()
                await self.boundary_cases()
            remaining = await asyncio.to_thread(
                self.client.containers.list, all=True, filters={"label": "audit-harness.attempt-id"}
            )
            own = []
            for c in remaining:
                audit_id = c.labels.get("audit-harness.audit-id", "")
                if audit_id.startswith(("safety-", "existing-safety", "config-")):
                    own.append(c.id)
            self.record("CLEANUP", "task-resource-cleanup", not own, {"remaining": own})
        finally:
            if self.api:
                self.api.terminate()
                self.api.wait(timeout=20)
            if self.api_log and not self.api_log.closed:
                self.api_log.close()
            self.target.shutdown()
            self.target.server_close()
            self.client.close()
        write(
            self.root / "summary.json",
            {
                "checks": len(self.checks),
                "passed": sum(x["passed"] for x in self.checks),
                "failed": sum(not x["passed"] for x in self.checks),
                "fixture_sha256": hashlib.sha256((FIXTURES / "server.py").read_bytes()).hexdigest(),
                "network_hits": self.network_hits,
            },
        )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mock-only", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    run = Verify(args.output)
    await run.run(mock_only=args.mock_only, build_only=args.build_only)
    print(run.root, flush=True)
    return int(any(not x["passed"] for x in run.checks))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
