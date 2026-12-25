#!/usr/bin/env python3
# ruff: noqa: E402
"""Reproducible real Docker acceptance. Uses isolated snapshots and its own DB.

Run from repository root with the project's Python environment. No real LLM calls.
"""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import certifi
import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import docker
from app.core.config import Settings
from app.db.base import Base
from app.dependencies import build_audit_service
from app.environments.compose import LABEL, ComposeEnvironment
from app.environments.execution import code_snapshot
from app.environments.http_execution import execute_existing
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.audit import AuditCreateRequest
from app.schemas.environment import EnvironmentInput
from app.services.project_service import ProjectService


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def git(repo, *args):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Audit",
        "GIT_AUTHOR_EMAIL": "audit@local",
        "GIT_COMMITTER_NAME": "Audit",
        "GIT_COMMITTER_EMAIL": "audit@local",
    }
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True
    ).stdout.strip()


def commit(repo, message):
    git(repo, "add", "-A")
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo).returncode
    if staged:
        git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def snapshot(source, target):
    shutil.copytree(
        source, target, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".env")
    )
    git(target, "init")
    return target


class Verification:
    def __init__(self, args):
        self.output = args.output.resolve()
        self.output.mkdir(parents=True, exist_ok=False)
        self.client = docker.from_env()
        self.deps = args.deps_image
        self.harness_source = args.harness_snapshot.resolve()
        self.settings = Settings(
            _env_file=None,
            audit_repo_root=self.output,
            workspace_root=self.output / "audits",
            test_suite_cache_root=self.output / "cache",
            recovery_memory_root=self.output / "memory",
            dependency_images_enabled=False,
            python_runtime_images_raw=f"3.11={self.deps}",
            sandbox_allowed_images_raw=self.deps,
            sandbox_user="0:0",
            compose_allowed_images=[
                self.deps,
                "audit-harness/python-basic:3.11",
                "postgres:16-alpine",
                "pgvector/pgvector:pg16",
                "redis:7-alpine",
            ],
            service_startup_timeout_seconds=15,
            default_timeout_seconds=120,
            environment_allowed_networks=["127.0.0.0/8", "::1/128"],
        )
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
        os.environ.setdefault("SEMGREP_ENABLE_VERSION_CHECK", "0")
        self.items = []
        self.only = args.only

    def record(self, name, passed, detail):
        self.items.append({"name": name, "passed": bool(passed), "detail": detail})
        write(self.output / "checks.json", self.items)
        print(name, "PASS" if passed else "FAIL", flush=True)

    async def compose(self, name, repo, env, suite, policy="disabled"):
        directory = self.output / "direct" / name
        directory.mkdir(parents=True)
        if policy == "mock":
            write(
                directory / "llm_mock_rules.json",
                {"version": 1, "profile": "generic-agent", "rules": []},
            )
        out = await ComposeEnvironment(self.settings).execute(
            environment=env,
            suite=suite,
            workspace=repo,
            audit_input=directory,
            audit_id=self.output.name + ":" + name,
            snapshot=code_snapshot(repo),
            llm_policy=policy,
        )
        write(directory / "result.json", out)
        return out

    def prepare_harness(self):
        repo = snapshot(self.harness_source, self.output / "harnessprd")
        (repo / "Dockerfile.audit").write_text(
            f'FROM {self.deps}\nUSER root\nCOPY . /workspace\nWORKDIR /workspace\nCMD ["python", "audit_existing.py"]\n'  # noqa: E501
        )
        (repo / ".dockerignore").write_text(".git\n__pycache__\n*.pyc\n.env\n")
        # Observed target version is explicitly self-reported, not attestation.
        (repo / "audit_existing.py").write_text("""import os,runpy,uvicorn
original=uvicorn.run
def run(app,**kwargs):
    @app.get("/__audit/version")
    def version():
        return {"commit":os.environ.get("AUDIT_DEPLOY_COMMIT","unknown")}
    @app.get("/__audit/hold")
    async def hold(seconds:int=1):
        import asyncio
        await asyncio.sleep(min(seconds,60))
        return {"ok":True}
    @app.get("/__audit/barrier")
    def barrier():
        from pathlib import Path
        return {"status":"completed" if Path('/tmp/audit-release').exists() else "running"}
    @app.get("/__audit/protected")
    def protected(request:__import__('fastapi').Request):
        from fastapi import HTTPException
        if request.headers.get('X-Test-Token') != 'topic6-fake-token':
            raise HTTPException(status_code=401,detail='unauthorized')
        return {"ok":True,"echo":request.headers.get('X-Test-Token')}
    original(app,**kwargs)
uvicorn.run=run
runpy.run_path(".audit-harness/run_backend.py",run_name="__main__")
""")
        commit(repo, "Freeze harnessprd environment acceptance snapshot")
        suite = AcceptanceTestSuite.model_validate_json(
            (repo / ".audit-harness/tests/api-acceptance.json").read_text()
        )
        env = EnvironmentInput.model_validate(
            {
                "mode": "temporary",
                "provider": "compose",
                "readiness": {
                    "path": "/health",
                    "assertions": [{"path": "status", "operator": "equals", "expected": "healthy"}],
                },
                "data": {
                    "access": "dedicated",
                    "namespace": "task-sqlite",
                    "cleanup": "suite",
                    "cleanup_test_ids": ["delete", "read_deleted"],
                    "reason": "task-specific SQLite",
                },
                "compose": {
                    "content": {
                        "services": {
                            "api": {"build": {"context": ".", "dockerfile": "Dockerfile.audit"}}
                        }
                    },
                    "target_service": "api",
                    "port": 8000,
                },
            }
        )
        return repo, suite, env

    async def audit(
        self, session, project, repo, name, environment=None, *, mode="full", base=None, patch=None
    ):
        service = build_audit_service(session, self.settings)
        payload = {
            "requester_id": "topic6-verification",
            "project_id": project.project_id,
            "repo": str(repo),
            "audit_mode": mode,
            "llm_policy": "disabled",
            "api_document_markdown": (repo / ".audit-harness/API.md").read_text()
            if (repo / ".audit-harness/API.md").exists()
            else (repo / "API.md").read_text(),
        }
        if environment:
            payload["environment"] = environment.model_dump(mode="json")
        if mode == "change":
            payload.update(base_commit=base, patch=patch)
        request = AuditCreateRequest.model_validate(payload)
        job = await service.create(request)
        await service.run(job.id, request)
        job = await service.get(job.id)
        report = service.report_service.build(job)
        write(self.output / "reports" / f"{name}.json", report)
        return job, report

    async def main(self):
        engine = create_async_engine(f"sqlite+aiosqlite:///{self.output / 'audit.db'}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            repo, suite, env = self.prepare_harness()
            if self.only in {"all", "harness"}:
                async with session_factory() as session:
                    project = await ProjectService(session, self.settings).register(
                        name="harnessprd-topic6", repo=str(repo)
                    )
                    await ProjectService(session, self.settings).set_environment(
                        project.project_id, env
                    )
                    first, report = await self.audit(
                        session, project, repo, "harness-compose-baseline"
                    )
                    self.record(
                        "harness-compose-baseline",
                        report["api_validation"]["passed_tests"] == len(suite.tests),
                        {"audit_id": first.id, "gate": report["quality"]["gate"]["status"]},
                    )
                    await ProjectService(session, self.settings).set_baseline(
                        project.project_id, first
                    )
                    second, report = await self.audit(
                        session, project, repo, "harness-compose-repeat"
                    )
                    self.record(
                        "harness-compose-repeat",
                        report["quality"]["gate"]["status"] == "pass",
                        {"audit_id": second.id, "gate": report["quality"]["gate"]["status"]},
                    )
                    # A queued task keeps its original project default after later edits.
                    service = build_audit_service(session, self.settings)
                    request = AuditCreateRequest(
                        requester_id="snapshot",
                        project_id=project.project_id,
                        repo=str(repo),
                        audit_mode="full",
                        llm_policy="disabled",
                        api_document_markdown="GET /health",
                    )
                    pending = await service.create(request)
                    changed = env.model_copy(deep=True)
                    changed.readiness.path = "/changed-later"
                    await ProjectService(session, self.settings).set_environment(
                        project.project_id, changed
                    )
                    frozen = json.loads(
                        (
                            self.settings.workspace_root / pending.id / "audit_request.json"
                        ).read_text()
                    )
                    self.record(
                        "project-default-snapshot",
                        frozen["environment"]["readiness"]["path"] == "/health"
                        and frozen["environment_source"] == "project",
                        {"audit_id": pending.id},
                    )
                    # Mark the configuration-only probe as intentionally not dispatched.
                    pending.status = "failed"
                    pending.error_message = "configuration snapshot check only"
                    await service.audit_repo.save(pending)
                    await ProjectService(session, self.settings).set_environment(
                        project.project_id, env
                    )
                    await self.existing_cases(session, project, repo, suite, env)
            elif self.only == "connection":
                async with session_factory() as session:
                    project = await ProjectService(session, self.settings).register(
                        name="harnessprd-connection", repo=str(repo)
                    )
                    await self.existing_cases(session, project, repo, suite, env)
            if self.only == "dependencies":
                await self.dependency_replacement()
            if self.only == "failures":
                await self.failure_cases(repo, suite, env)
            if self.only == "parallel":
                await self.parallel_and_failures(repo, suite, env)
            if self.only in {"all", "extras"}:
                await self.parallel_and_failures(repo, suite, env)
                await self.failure_cases(repo, suite, env)
                await self.dependency_case()
                await self.external_dependency_case()
                await self.generated_suite_case()
            if self.only in {"all", "incremental"}:
                await self.incremental_regression(session_factory)
            if self.only in {"all", "legacy", "legacy-sse"}:
                await self.legacy_regression(session_factory)
            leaked = await asyncio.to_thread(
                self.client.containers.list, all=True, filters={"label": LABEL}
            )
            owners = set()
            for result_path in self.output.rglob("result.json"):
                result = json.loads(result_path.read_text())
                owner = (result.get("environment") or {}).get("owner")
                if owner:
                    owners.add(owner)
            for result_path in (self.output / "reports").glob("*.json"):
                owner = (json.loads(result_path.read_text()).get("environment") or {}).get("owner")
                if owner:
                    owners.add(owner)
            leaked = [
                c
                for c in leaked
                if c.labels.get(LABEL) in owners
                or c.labels.get("audit-harness.audit-id", "").startswith(self.output.name + ":")
            ]
            self.record(
                "no-topic6-resource-leaks", not leaked, {"remaining": [x.id for x in leaked]}
            )
        finally:
            await engine.dispose()
            self.client.close()
        write(
            self.output / "summary.json",
            {
                "passed": sum(x["passed"] for x in self.items),
                "failed": sum(not x["passed"] for x in self.items),
                "checks": self.items,
            },
        )

    async def existing_cases(self, session, project, repo, suite, compose_env):
        tag = "audit-topic6-existing:" + self.output.name.lower().replace("_", "-")
        image, _ = await asyncio.to_thread(
            self.client.images.build, path=str(repo), dockerfile="Dockerfile.audit", tag=tag
        )
        container = await asyncio.to_thread(
            self.client.containers.run,
            image.id,
            command=["python", "audit_existing.py"],
            environment={"AUDIT_DEPLOY_COMMIT": git(repo, "rev-parse", "HEAD")},
            ports={"8000/tcp": ("127.0.0.1", None)},
            labels={"audit-topic6.verification": self.output.name},
            detach=True,
        )
        try:
            await asyncio.to_thread(container.reload)
            port = container.attrs["NetworkSettings"]["Ports"]["8000/tcp"][0]["HostPort"]
            base = f"http://127.0.0.1:{port}"
            self.settings.environment_allowed_targets = [base]
            data = compose_env.model_dump(mode="json")
            data.update(
                mode="existing",
                provider="legacy",
                compose=None,
                base_url=base,
                version_probe={"path": "/__audit/version", "json_path": "commit"},
            )
            env = EnvironmentInput.model_validate(data)
            await self.wait_http(base + "/health")
            _, report = await self.audit(session, project, repo, "harness-existing", env)
            self.record(
                "harness-existing",
                report["api_validation"]["passed_tests"] == len(suite.tests)
                and report["quality"]["gate"]["status"] == "inconclusive"
                and all(x["status"] == "not_executed" for x in report["local_checks"]),
                {
                    "api": report["api_validation"]["passed_tests"],
                    "gate": report["quality"]["gate"],
                    "deployment": report["environment"]["deployment"],
                },
            )
            async with httpx.AsyncClient(trust_env=False) as client:
                self.record(
                    "existing-service-preserved",
                    (await client.get(base + "/health")).status_code == 200,
                    {"container": container.id},
                )
            os.environ["AUDIT_TOPIC6_TOKEN"] = "topic6-fake-token"
            self.settings.environment_allowed_credentials = ["AUDIT_TOPIC6_TOKEN"]
            protected = env.model_copy(deep=True)
            protected.readiness.path = "/__audit/protected"
            protected.readiness.assertions = []
            denied = await execute_existing(
                self.settings, protected, suite, code_snapshot(repo), "disabled"
            )
            self.record(
                "existing-authentication-failure",
                not denied["environment"]["api_executed"],
                denied["environment"],
            )
            protected.auth_refs = {"X-Test-Token": "AUDIT_TOPIC6_TOKEN"}
            auth_suite = AcceptanceTestSuite.model_validate(
                {
                    "id": "auth",
                    "tests": [
                        {
                            "id": "protected",
                            "name": "protected",
                            "method": "GET",
                            "path": "/__audit/protected",
                            "expected_status": 200,
                            "category": "happy_path",
                        }
                    ],
                }
            )
            protected.data.cleanup = "retain"
            protected.data.cleanup_test_ids = []
            authorized = await execute_existing(
                self.settings, protected, auth_suite, code_snapshot(repo), "disabled"
            )
            write(self.output / "direct" / "existing-auth.json", authorized)
            self.record(
                "existing-authentication-and-redaction",
                authorized.get("result")
                and authorized["result"]["failed"] == 0
                and "topic6-fake-token" not in json.dumps(authorized),
                authorized,
            )
            del os.environ["AUDIT_TOPIC6_TOKEN"]
            for name, updates in [
                ("unreachable", {"base_url": "http://127.0.0.1:1"}),
                ("not-ready", {"readiness": {"path": "/missing", "timeout_seconds": 0.2}}),
                ("unknown-version", {"version_probe": None}),
                ("mismatched-version", {"version_probe": {"path": "/", "json_path": "version"}}),
            ]:
                case = EnvironmentInput.model_validate({**env.model_dump(mode="json"), **updates})
                self.settings.environment_allowed_targets = [case.base_url]
                out = await execute_existing(
                    self.settings, case, suite, code_snapshot(repo), "disabled"
                )
                write(self.output / "direct" / f"existing-{name}.json", out)
                if name in {"unreachable", "not-ready"}:
                    valid = not out["environment"]["api_executed"] and out["result"] is None
                else:
                    valid = (
                        out["result"] is not None
                        and out["environment"]["deployment"]["status"] != "reported_match"
                    )
                self.record("existing-" + name, valid, out["environment"])
        finally:
            await asyncio.to_thread(container.remove, force=True)
            await asyncio.to_thread(self.client.images.remove, tag)

    async def wait_http(self, url):
        async with httpx.AsyncClient(trust_env=False) as client:
            for _ in range(100):
                try:
                    response = await client.get(url, timeout=1)
                    if response.status_code == 200:
                        return response
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.2)
        raise RuntimeError("verification target did not start")

    async def parallel_and_failures(self, repo, suite, env):
        # Same source, distinct task workspaces, identifiers and ephemeral SQLite files.
        copies = []
        for name in ("parallel-a", "parallel-b"):
            dest = self.output / name
            shutil.copytree(repo, dest)
            copies.append(dest)
        tasks = []
        for name, path in zip(("parallel-a", "parallel-b"), copies, strict=True):
            parallel_suite = suite.model_copy(deep=True)
            from app.schemas.acceptance_test import AcceptanceTest

            parallel_suite.tests.append(
                AcceptanceTest(
                    id="hold",
                    name="hold",
                    method="GET",
                    path="/__audit/barrier",
                    poll={
                        "interval_ms": 200,
                        "timeout_ms": 90000,
                        "until": {"path": "status", "operator": "equals", "expected": "completed"},
                    },
                    expected_status=200,
                    category="happy_path",
                    depends_on=["versions"],
                )
            )
            tasks.append(asyncio.create_task(self.compose(name, path, env, parallel_suite)))
        apps = []
        for _ in range(150):
            containers = await asyncio.to_thread(
                self.client.containers.list, filters={"label": LABEL}
            )
            apps = [c for c in containers if c.labels.get("com.docker.compose.service") == "api"]
            if len(apps) == 2:
                break
            await asyncio.sleep(0.25)

        async def request(container, method, path, body=None):
            code = (
                "import httpx,json; r=httpx.request("
                + repr(method)
                + ","
                + repr("http://127.0.0.1:8000" + path)
                + ",json="
                + repr(body)
                + ",trust_env=False); print(json.dumps({'status':r.status_code,'body':r.json()}))"
            )
            for _ in range(20):
                try:
                    result = await asyncio.to_thread(container.exec_run, ["python", "-c", code])
                    if result.exit_code == 0:
                        return json.loads(result.output)
                except Exception:
                    pass
                await asyncio.sleep(0.25)
            return {"status": 0, "body": {}}

        cross_isolated = False
        if len(apps) == 2:
            created = await request(
                apps[0],
                "POST",
                "/api/session/save",
                {"session_data": {"prdContent": "parallel sentinel"}},
            )
            if created["status"] == 200:
                resource = created["body"]["id"]
                cross = await request(apps[1], "GET", "/api/session/" + resource)
                cross_isolated = cross["status"] == 404
                await request(apps[0], "DELETE", "/api/session/" + resource)
        other_alive = False
        if len(apps) == 2:
            apps.sort(key=lambda c: c.labels.get("audit-harness.audit-id", ""))
            await asyncio.to_thread(
                apps[0].exec_run,
                ["python", "-c", "from pathlib import Path; Path('/tmp/audit-release').touch()"],
            )
            # The first task is deliberately released before the second. A polling
            # barrier avoids timing assumptions about build and cleanup duration.
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            try:
                other_alive = (await request(apps[1], "GET", "/health"))["status"] == 200
                await asyncio.to_thread(
                    apps[1].exec_run,
                    [
                        "python",
                        "-c",
                        "from pathlib import Path; Path('/tmp/audit-release').touch()",
                    ],
                )
            except Exception:
                other_alive = False
        outputs = await asyncio.gather(*tasks)
        owners = [x["environment"]["owner"] for x in outputs]
        ids = [{r["id"] for r in x["environment"]["resources"]} for x in outputs]
        self.record(
            "parallel-isolation",
            all(x.get("result") and x["result"]["failed"] == 0 for x in outputs)
            and owners[0] != owners[1]
            and not ids[0].intersection(ids[1])
            and cross_isolated
            and other_alive,
            {
                "owners": owners,
                "cross_resource_404": cross_isolated,
                "other_alive_after_first_cleanup": other_alive,
                "results": [x.get("result") and x["result"]["passed"] for x in outputs],
            },
        )
        broken = env.model_copy(deep=True)
        broken.compose.content["services"]["api"]["command"] = [
            "python",
            "-c",
            "raise SystemExit(9)",
        ]
        out = await self.compose("partial-start-failure", repo, broken, suite)
        self.record(
            "partial-start-failure",
            not out["environment"]["api_executed"]
            and out["environment"]["cleanup"]["status"] == "passed",
            out["environment"],
        )
        unsafe = env.model_copy(deep=True)
        unsafe.compose.content["services"]["api"]["privileged"] = True
        out = await self.compose("unsafe-compose", repo, unsafe, suite)
        self.record(
            "unsafe-compose-refused",
            not out["environment"]["resources"] and not out["environment"]["api_executed"],
            out["environment"],
        )

    async def dependency_replacement(self):
        repo = self.output / "dependency-replacement"
        repo.mkdir()
        (repo / "README.md").write_text("Compose database replacement checks")
        git(repo, "init")
        commit(repo, "Compose dependency replacement fixture")
        api_code = """from http.server import HTTPServer, BaseHTTPRequestHandler
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')
HTTPServer(('0.0.0.0',8000),Handler).serve_forever()
"""
        suite = AcceptanceTestSuite.model_validate(
            {
                "id": "database-replacement",
                "tests": [
                    {
                        "id": "health",
                        "name": "health",
                        "method": "GET",
                        "path": "/health",
                        "expected_status": 200,
                        "category": "happy_path",
                        "assertions": [{"path": "ok", "operator": "equals", "expected": True}],
                    }
                ],
            }
        )
        os.environ["AUDIT_DEPENDENCY_TEST_PASSWORD"] = "dependency-test-only-password"
        self.settings.environment_allowed_credentials.append("AUDIT_DEPENDENCY_TEST_PASSWORD")
        try:
            for name, image, vector in [
                ("postgres-redis", "postgres:16-alpine", False),
                ("pgvector-redis", "pgvector/pgvector:pg16", True),
            ]:
                sql = (
                    "CREATE TABLE ordinary_probe(id int PRIMARY KEY,value text); "
                    "INSERT INTO ordinary_probe VALUES(1,'written'); "
                    "DO $$ BEGIN IF (SELECT value FROM ordinary_probe WHERE id=1) <> 'written' "
                    "THEN RAISE EXCEPTION 'ordinary readback failed'; END IF; END $$; "
                )
                if vector:
                    sql += (
                        "CREATE EXTENSION IF NOT EXISTS vector; "
                        "CREATE TABLE vector_probe(id int PRIMARY KEY,embedding vector(3)); "
                        "INSERT INTO vector_probe VALUES(1,'[1,0,0]'),(2,'[0,1,0]'); "
                        "DO $$ BEGIN IF (SELECT id FROM vector_probe ORDER BY embedding <-> "
                        "'[1,0,0]'::vector LIMIT 1) <> 1 THEN "
                        "RAISE EXCEPTION 'vector ranking failed'; "
                        "END IF; END $$; SELECT 'VECTOR_OK' AS result; "
                    )
                sql += "DELETE FROM ordinary_probe WHERE id=1; SELECT 'DATABASE_OK' AS result;"
                config = {
                    "services": {
                        "api": {
                            "image": self.settings.compose_executor_image,
                            "command": ["python", "-c", api_code],
                        },
                        "postgres": {
                            "image": image,
                            "environment": {
                                "POSTGRES_DB": "vector_db",
                                "POSTGRES_USER": "vector_user",
                                "POSTGRES_PASSWORD": "${DB_PASSWORD}",
                            },
                            "volumes": ["database:/var/lib/postgresql/data"],
                            "healthcheck": {
                                "test": [
                                    "CMD",
                                    "pg_isready",
                                    "-U",
                                    "vector_user",
                                    "-d",
                                    "vector_db",
                                ],
                                "interval": "1s",
                                "timeout": "2s",
                                "retries": 15,
                            },
                        },
                        "db-init": {
                            "image": image,
                            "environment": {"PGPASSWORD": "${DB_PASSWORD}"},
                            "depends_on": {"postgres": {"condition": "service_healthy"}},
                            "command": [
                                "psql",
                                "-h",
                                "postgres",
                                "-U",
                                "vector_user",
                                "-d",
                                "vector_db",
                                "-v",
                                "ON_ERROR_STOP=1",
                                "-c",
                                sql.replace("$", "$$"),
                            ],
                        },
                        "redis": {
                            "image": "redis:7-alpine",
                            "healthcheck": {
                                "test": [
                                    "CMD-SHELL",
                                    "redis-cli SET audit_key audit_value && "
                                    'test "$(redis-cli GET audit_key)" = audit_value',
                                ],
                                "interval": "1s",
                                "timeout": "2s",
                                "retries": 10,
                            },
                        },
                    },
                    "volumes": {"database": {}},
                }
                env = EnvironmentInput.model_validate(
                    {
                        "provider": "compose",
                        "readiness": {},
                        "data": {
                            "access": "dedicated",
                            "namespace": name,
                            "cleanup": "retain",
                            "reason": "task volume is removed",
                        },
                        "compose": {
                            "content": config,
                            "target_service": "api",
                            "port": 8000,
                            "init_services": ["db-init"],
                            "credential_refs": {"DB_PASSWORD": "AUDIT_DEPENDENCY_TEST_PASSWORD"},
                        },
                    }
                )
                out = await self.compose(name, repo, env, suite)
                states = out["environment"].get("service_states", [])
                init_logs = "\n".join(
                    x.get("logs", "") for x in states if x.get("service") == "db-init"
                )
                valid = (
                    out.get("result")
                    and out["result"]["failed"] == 0
                    and "DATABASE_OK" in init_logs
                    and (not vector or "VECTOR_OK" in init_logs)
                    and out["environment"]["cleanup"]["status"] == "passed"
                )
                self.record(name + "-replacement", valid, out["environment"])
        finally:
            del os.environ["AUDIT_DEPENDENCY_TEST_PASSWORD"]

    async def failure_cases(self, repo, suite, env):
        for name, initialization in [
            ("initialization-failure", True),
            ("unhealthy-dependency", False),
        ]:
            broken = env.model_copy(deep=True)
            if initialization:
                broken.compose.content["services"]["init"] = {
                    "image": self.settings.compose_executor_image,
                    "command": ["python", "-c", "raise SystemExit(9)"],
                }
                broken.compose.init_services = ["init"]
            else:
                broken.compose.content["services"]["dependency"] = {
                    "image": self.settings.compose_executor_image,
                    "command": ["python", "-c", "import time; time.sleep(120)"],
                    "healthcheck": {
                        "test": ["CMD", "python", "-c", "raise SystemExit(1)"],
                        "interval": "1s",
                        "timeout": "1s",
                        "retries": 1,
                    },
                }
            out = await self.compose(name, repo, broken, suite)
            self.record(
                name,
                not out["environment"]["api_executed"]
                and out["environment"]["cleanup"]["status"] == "passed"
                and out["result"] is None,
                out["environment"],
            )

    async def dependency_case(self):
        repo = self.output / "dependency-demo"
        repo.mkdir()
        (repo / "Dockerfile").write_text(
            "FROM audit-harness/python-basic:3.11\nUSER root\nCOPY . /workspace\nWORKDIR /workspace\n"  # noqa: E501
        )
        (repo / "store.py").write_text("""from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data=b'healthy'
        if self.path=='/object' and Path('/data/object').exists():
            data=Path('/data/object').read_bytes()
        self.send_response(200);self.end_headers();self.wfile.write(data)
    def do_PUT(self):
        Path('/data/object').write_bytes(self.rfile.read(int(self.headers['Content-Length'])))
        self.send_response(200);self.end_headers();self.wfile.write(b'ok')
HTTPServer(('0.0.0.0',9000),Handler).serve_forever()
""")
        (repo / "app.py").write_text("""import httpx
from fastapi import FastAPI
app=FastAPI()
@app.get('/health')
def health(): return {'ok':True}
@app.get('/model')
def model():
    import os
    reply=httpx.post(os.environ['OPENAI_BASE_URL']+'/chat/completions',
        json={'model':'mock','messages':[{'role':'user','content':'hello'}]},trust_env=False)
    return {'has_content':bool(reply.json()['choices'][0]['message']['content'])}
@app.get('/roundtrip')
def roundtrip():
    with httpx.Client(trust_env=False) as client:
        client.put('http://objects:9000/object',content=b'task-object')
        return {'value':client.get('http://objects:9000/object').text}
""")
        git(repo, "init")
        commit(repo, "HTTP object dependency fixture")
        health = {
            "test": [
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9000/health')",
            ],
            "interval": "1s",
            "timeout": "2s",
            "retries": 10,
        }
        env = EnvironmentInput.model_validate(
            {
                "provider": "compose",
                "readiness": {},
                "compose": {
                    "content": {
                        "services": {
                            "api": {
                                "build": ".",
                                "command": [
                                    "python",
                                    "-m",
                                    "uvicorn",
                                    "app:app",
                                    "--host",
                                    "0.0.0.0",
                                    "--port",
                                    "8000",
                                ],
                            },
                            "objects": {
                                "build": ".",
                                "command": ["python", "store.py"],
                                "healthcheck": health,
                                "volumes": ["objects:/data"],
                            },
                        },
                        "volumes": {"objects": {}},
                    },
                    "target_service": "api",
                    "port": 8000,
                },
                "data": {
                    "access": "dedicated",
                    "namespace": "task-object",
                    "cleanup": "retain",
                    "reason": "task volume removed",
                },
            }
        )
        suite = AcceptanceTestSuite.model_validate(
            {
                "id": "dependency",
                "tests": [
                    {
                        "id": "roundtrip",
                        "name": "roundtrip",
                        "method": "GET",
                        "path": "/roundtrip",
                        "expected_status": 200,
                        "category": "happy_path",
                        "assertions": [
                            {"path": "value", "operator": "equals", "expected": "task-object"}
                        ],
                    }
                ],
            }
        )
        out = await self.compose("new-http-object-dependency", repo, env, suite)
        self.record(
            "ordinary-new-dependency",
            out.get("result")
            and out["result"]["failed"] == 0
            and out["environment"]["cleanup"]["status"] == "passed",
            out["environment"],
        )

        mock_suite = AcceptanceTestSuite.model_validate(
            {
                "id": "model-mock",
                "tests": [
                    {
                        "id": "model",
                        "name": "model",
                        "method": "GET",
                        "path": "/model",
                        "expected_status": 200,
                        "category": "happy_path",
                        "assertions": [
                            {"path": "has_content", "operator": "equals", "expected": True}
                        ],
                    }
                ],
            }
        )
        mocked = await self.compose("compose-model-mock", repo, env, mock_suite, policy="mock")
        self.record(
            "compose-model-mock",
            mocked.get("result")
            and mocked["result"]["failed"] == 0
            and mocked["environment"].get("mock", {}).get("observed_calls", 0) > 0,
            mocked["environment"],
        )
        database_env = env.model_copy(deep=True)
        database_env.compose.content["services"].update(
            {
                "postgres": {
                    "image": "postgres:16-alpine",
                    "environment": {
                        "POSTGRES_USER": "audit",
                        "POSTGRES_DB": "audit",
                        "POSTGRES_PASSWORD": "${DB_PASSWORD}",
                    },
                    "volumes": ["database:/var/lib/postgresql/data"],
                    "healthcheck": {
                        "test": ["CMD", "psql", "-U", "audit", "-d", "audit", "-c", "SELECT 1"],
                        "interval": "1s",
                        "timeout": "3s",
                        "retries": 15,
                    },
                },
                "redis": {
                    "image": "redis:7-alpine",
                    "healthcheck": {
                        "test": ["CMD", "redis-cli", "ping"],
                        "interval": "1s",
                        "timeout": "2s",
                        "retries": 15,
                    },
                },
            }
        )
        database_env.compose.content["volumes"]["database"] = {}
        database_env.compose.credential_refs = {"DB_PASSWORD": "AUDIT_TOPIC6_DB_PASSWORD"}
        self.settings.environment_allowed_credentials.append("AUDIT_TOPIC6_DB_PASSWORD")
        os.environ["AUDIT_TOPIC6_DB_PASSWORD"] = "topic6-db-fake"
        try:
            database = await self.compose("postgres-redis-compose", repo, database_env, suite)
            self.record(
                "postgres-redis-compose",
                database.get("result")
                and database["result"]["failed"] == 0
                and database["environment"]["cleanup"]["status"] == "passed"
                and "topic6-db-fake" not in json.dumps(database),
                database["environment"],
            )
        finally:
            del os.environ["AUDIT_TOPIC6_DB_PASSWORD"]

    async def external_dependency_case(self):
        # The external HTTP fixture is managed by the test harness, not Audit.
        service = await asyncio.to_thread(
            self.client.containers.run,
            self.settings.compose_executor_image,
            command=["python", "-m", "http.server", "9000"],
            ports={"9000/tcp": ("0.0.0.0", None)},
            detach=True,
        )
        try:
            await asyncio.to_thread(service.reload)
            port = int(service.attrs["NetworkSettings"]["Ports"]["9000/tcp"][0]["HostPort"])
            probe = await asyncio.to_thread(
                self.client.containers.run,
                self.settings.compose_executor_image,
                command=[
                    "python",
                    "-c",
                    "import socket,json; print(json.dumps(sorted({x[4][0] for x in socket.getaddrinfo('host.docker.internal',80,type=socket.SOCK_STREAM)})))",  # noqa: E501
                ],
                remove=True,
            )
            import ipaddress

            addresses = json.loads(probe)
            self.settings.compose_allowed_external_targets = [f"host.docker.internal:{port}"]
            self.settings.compose_allowed_external_networks = [
                str(ipaddress.ip_network(x, strict=False)) for x in addresses
            ]
            repo = self.output / "external-demo"
            repo.mkdir()
            (repo / "Dockerfile").write_text(
                "FROM audit-harness/python-basic:3.11\nUSER root\nCOPY . /workspace\nWORKDIR /workspace\n"  # noqa: E501
            )
            (repo / "app.py").write_text(
                "import httpx\nfrom fastapi import FastAPI\napp=FastAPI()\n@app.get('/health')\ndef health(): return {'ok':True}\n@app.get('/external')\ndef external(): return {'status':httpx.get('http://audit-external-files:"  # noqa: E501
                + str(port)
                + "/',trust_env=False).status_code}\n"
            )
            git(repo, "init")
            commit(repo, "External TCP dependency fixture")
            env = EnvironmentInput.model_validate(
                {
                    "provider": "compose",
                    "readiness": {},
                    "compose": {
                        "content": {
                            "services": {
                                "api": {
                                    "build": ".",
                                    "command": [
                                        "python",
                                        "-m",
                                        "uvicorn",
                                        "app:app",
                                        "--host",
                                        "0.0.0.0",
                                        "--port",
                                        "8000",
                                    ],
                                }
                            }
                        },
                        "target_service": "api",
                        "port": 8000,
                        "external_dependencies": [
                            {"name": "files", "host": "host.docker.internal", "port": port}
                        ],
                    },
                }
            )
            suite = AcceptanceTestSuite.model_validate(
                {
                    "id": "external",
                    "tests": [
                        {
                            "id": "external",
                            "name": "external",
                            "method": "GET",
                            "path": "/external",
                            "category": "happy_path",
                            "expected_status": 200,
                            "assertions": [
                                {"path": "status", "operator": "equals", "expected": 200}
                            ],
                        }
                    ],
                }
            )
            out = await self.compose("external-dependency", repo, env, suite)
            await asyncio.to_thread(service.reload)
            self.record(
                "external-dependency-retained",
                out.get("result")
                and out["result"]["failed"] == 0
                and service.status == "running"
                and out["environment"]["cleanup"]["status"] == "passed",
                out["environment"],
            )
        finally:
            await asyncio.to_thread(service.remove, force=True)

    async def generated_suite_case(self):
        # Reuse the actual model-generated suite frozen during Topic 5; no new generation cost.
        frozen = (
            ROOT
            / "eval/results/delivery_generated_baseline-20261105T113702Z/server/document_generated/workspace/6eb261fc-4c90-4d01-a220-d34f6352fd92/audit-input/acceptance_suite.json"  # noqa: E501
        )
        if not frozen.exists():
            self.record(
                "frozen-generated-suite", False, {"reason": "Topic 5 suite artifact missing"}
            )
            return
        suite = AcceptanceTestSuite.model_validate_json(frozen.read_text())
        repo = snapshot(
            ROOT / "eval/fixtures/projects/session_api/correct", self.output / "generated-session"
        )
        (repo / "Dockerfile").write_text(
            'FROM audit-harness/python-basic:3.11\nUSER root\nCOPY . /workspace\nWORKDIR /workspace\nCMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8000"]\n'  # noqa: E501
        )
        commit(repo, "Frozen generated suite environment fixture")
        env = EnvironmentInput.model_validate(
            {
                "provider": "compose",
                "readiness": {"path": "/openapi.json"},
                "compose": {
                    "content": {"services": {"api": {"build": "."}}},
                    "target_service": "api",
                    "port": 8000,
                },
                "data": {
                    "access": "dedicated",
                    "namespace": "generated",
                    "cleanup": "retain",
                    "reason": "task data",
                },
            }
        )
        temporary = await self.compose("generated-temporary", repo, env, suite)
        image, _ = await asyncio.to_thread(
            self.client.images.build, path=str(repo), tag="audit-topic6-generated:temporary"
        )
        container = await asyncio.to_thread(
            self.client.containers.run,
            image.id,
            ports={"8000/tcp": ("127.0.0.1", None)},
            detach=True,
        )
        try:
            await asyncio.to_thread(container.reload)
            port = container.attrs["NetworkSettings"]["Ports"]["8000/tcp"][0]["HostPort"]
            base = f"http://127.0.0.1:{port}"
            await self.wait_http(base + "/openapi.json")
            self.settings.environment_allowed_targets = [base]
            existing = EnvironmentInput.model_validate(
                {
                    "mode": "existing",
                    "base_url": base,
                    "readiness": {"path": "/openapi.json"},
                    "data": {
                        "access": "dedicated",
                        "namespace": "generated",
                        "cleanup": "retain",
                        "reason": "disposable fixture",
                    },
                }
            )
            external = await execute_existing(
                self.settings, existing, suite, code_snapshot(repo), "disabled"
            )
            write(self.output / "direct" / "generated-existing.json", external)
            self.record(
                "frozen-generated-suite",
                all(x.get("result") and x["result"]["failed"] == 0 for x in [temporary, external]),
                {
                    "suite_sha256": hashlib.sha256(frozen.read_bytes()).hexdigest(),
                    "temporary": temporary.get("result"),
                    "existing": external.get("result"),
                },
            )
        finally:
            await asyncio.to_thread(container.remove, force=True)
            await asyncio.to_thread(self.client.images.remove, "audit-topic6-generated:temporary")

    async def incremental_regression(self, session_factory):
        repo = snapshot(
            ROOT / "eval/fixtures/projects/session_api/correct", self.output / "incremental-session"
        )
        base = commit(repo, "Incremental acceptance baseline")
        async with session_factory() as session:
            project = await ProjectService(session, self.settings).register(
                name="incremental-session", repo=str(repo)
            )
            first, _ = await self.audit(session, project, repo, "incremental-baseline")
            await ProjectService(session, self.settings).set_baseline(project.project_id, first)
            source = repo / "app.py"
            original = source.read_text()
            source.write_text(original + "\n# Acceptance comment; behavior unchanged.\n")
            patch = git(repo, "diff", "--", "app.py") + "\n"
            source.write_text(original)
            _, correct = await self.audit(
                session, project, repo, "incremental-correct", mode="change", base=base, patch=patch
            )
            source.write_text(
                (ROOT / "eval/fixtures/projects/session_api/save_not_persisted/app.py").read_text()
            )
            patch = git(repo, "diff", "--", "app.py") + "\n"
            source.write_text(original)
            _, defect = await self.audit(
                session, project, repo, "incremental-defect", mode="change", base=base, patch=patch
            )
            self.record(
                "legacy-incremental",
                correct["quality"]["gate"]["status"] == "pass"
                and defect["quality"]["gate"]["status"] == "fail"
                and defect["api_validation"]["failed_tests"] > 0,
                {
                    "correct_gate": correct["quality"]["gate"]["status"],
                    "defect_gate": defect["quality"]["gate"]["status"],
                    "defect_failed_tests": defect["api_validation"]["failed_tests"],
                },
            )

    async def legacy_regression(self, session_factory):
        families = (
            ("sse_gen",) if self.only == "legacy-sse" else ("session_api", "async_docs", "sse_gen")
        )
        for family in families:
            source = ROOT / "eval/fixtures/projects" / family
            repo = snapshot(source / "correct", self.output / ("legacy-" + family))
            commit(repo, "Correct version")
            async with session_factory() as session:
                project = await ProjectService(session, self.settings).register(
                    name=family, repo=str(repo)
                )
                first, _ = await self.audit(session, project, repo, f"{family}-baseline")
                await ProjectService(session, self.settings).set_baseline(project.project_id, first)
                _, report = await self.audit(session, project, repo, f"{family}-correct")
                correct = report["quality"]["gate"]["status"] == "pass"
                defects = []
                for directory in sorted(source.iterdir()):
                    if directory.name == "correct" or not directory.is_dir():
                        continue
                    for child in repo.iterdir():
                        if child.name == ".git":
                            continue
                        shutil.rmtree(child) if child.is_dir() else child.unlink()
                    shutil.copytree(directory, repo, dirs_exist_ok=True)
                    commit(repo, directory.name)
                    _, report = await self.audit(
                        session, project, repo, f"{family}-{directory.name}"
                    )
                    defects.append(
                        {
                            "version": directory.name,
                            "gate": report["quality"]["gate"]["status"],
                            "failed_tests": report["api_validation"]["failed_tests"],
                        }
                    )
                self.record(
                    "legacy-" + family,
                    correct
                    and len(defects) == 3
                    and all(x["gate"] == "fail" and x["failed_tests"] > 0 for x in defects),
                    {"correct": int(correct), "defects": defects},
                )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "tmp" / ("topic6-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")),
    )
    parser.add_argument(
        "--harness-snapshot", type=Path, default=ROOT / "tmp/harnessprd-e2e/root/repo"
    )
    parser.add_argument("--deps-image", default="audit-harness/python-deps:f9e7c9fb23279c0e")
    parser.add_argument(
        "--only",
        choices=(
            "all",
            "harness",
            "connection",
            "extras",
            "legacy",
            "parallel",
            "incremental",
            "failures",
            "legacy-sse",
            "dependencies",
        ),
        default="all",
    )
    args = parser.parse_args()
    verification = Verification(args)
    await verification.main()
    print(verification.output, flush=True)
    return int(any(not x["passed"] for x in verification.items))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
