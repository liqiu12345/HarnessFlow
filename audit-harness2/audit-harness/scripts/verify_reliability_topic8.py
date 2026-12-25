#!/usr/bin/env python3
"""Bounded local acceptance: one small fixture, real API/Worker/Docker, no business matrix."""

# ruff: noqa: E402
import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx

import docker
from app.core.config import Settings
from app.execution.context import instance_id
from app.security.access import LocalAccess


class Verification:
    def __init__(self, output, only):
        self.root = output.resolve()
        self.root.mkdir(parents=True, exist_ok=False)
        self.only = only
        self.results = []
        self.api = self.worker = None
        self.logs = []
        self.started = time.monotonic()
        self.completed = False
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.env = {
            **os.environ,
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.root / 'tasks.db'}",
            "WORKSPACE_ROOT": str(self.root / "jobs"),
            "AUDIT_REPO_ROOT": str(self.root / "repos"),
            "TRUSTED_EVIDENCE_ROOT": str(self.root / "vault"),
            "LOCAL_ACCESS_ROOT": str(self.root / "access"),
            "LOG_DIR": str(self.root / "logs"),
            "TEST_SUITE_CACHE_ROOT": str(self.root / "suite-cache"),
            "RECOVERY_MEMORY_ROOT": str(self.root / "memory"),
            "DEPENDENCY_IMAGES_ENABLED": "false",
            "LLM_API_KEY": "",
            "LLM_MODEL": "",
            "WORKER_CONCURRENCY": "2",
            "WORKER_HEARTBEAT_SECONDS": "0.4",
            "WORKER_LEASE_SECONDS": "4",
            "WORKER_POLL_SECONDS": "0.2",
            "WORKER_TASK_TIMEOUT_SECONDS": "100",
            "WORKER_CLEANUP_SECONDS": "12",
            "SERVICE_STARTUP_TIMEOUT_SECONDS": "1",
            "RECOVERY_HARD_MAX_ATTEMPTS": "1",
            "RECOVERY_BASE_RETRY_COUNT": "1",
            "DEFAULT_TIMEOUT_SECONDS": "45",
            "LOG_REQUEST_BODY": "false",
            "LOG_RESPONSE_BODY": "false",
        }
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}", timeout=15, trust_env=False
        )
        self.docker = docker.from_env(timeout=5)
        self.settings = Settings(
            _env_file=None,
            database_url=self.env["DATABASE_URL"],
            workspace_root=self.root / "jobs",
            local_access_root=self.root / "access",
        )
        self.filters = {"label": f"audit-harness.instance={instance_id(self.settings)}"}

    def save(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str))

    def record(self, case, passed, detail):
        self.results.append({"case": case, "passed": bool(passed), "detail": detail})
        self.save("checks.json", self.results)
        print(case, "PASS" if passed else "FAIL", flush=True)

    def spawn(self, name, args, extra=None):
        log = (self.root / (name + ".log")).open("wb")
        self.logs.append(log)
        return subprocess.Popen(
            [sys.executable, *args],
            cwd=ROOT,
            env={**self.env, **(extra or {})},
            stdout=log,
            stderr=log,
        )

    def wait(self, predicate, seconds=65):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if time.monotonic() - self.started > 600:
                raise TimeoutError("fixed acceptance exceeded its 10 minute budget")
            value = predicate()
            if value:
                return value
            time.sleep(0.2)
        raise TimeoutError("scenario did not reach its expected checkpoint")

    def start_api(self):
        self.api = self.spawn("api", ["-m", "app.server", "--port", str(self.port)])

        def ready():
            try:
                return self.http.get("/health").status_code == 200
            except httpx.HTTPError:
                return False

        self.wait(ready, 15)
        token = LocalAccess(self.root / "access").token()
        self.http.headers["Authorization"] = "Bearer " + token

    def start_worker(self, **extra):
        self.worker = self.spawn("worker-" + str(len(self.logs)), ["-m", "app.worker"], extra)

    def stop_worker(self, force=False):
        if self.worker and self.worker.poll() is None:
            self.worker.send_signal(signal.SIGKILL if force else signal.SIGTERM)
            self.worker.wait(timeout=20)
        self.worker = None

    def create(self, name, *, ok=True, startup_delay=0, slow_check=False):
        repo = self.root / "repos" / name
        repo.mkdir(parents=True)
        shutil.copyfile(ROOT / "tests/fixtures/reliability/server.py", repo / "server.py")
        (repo / "fixture.json").write_text(json.dumps({"ok": ok, "startup_delay": startup_delay}))
        memory = repo / ".audit-harness/tests"
        memory.mkdir(parents=True)
        shutil.copyfile(ROOT / "tests/fixtures/security/suite.json", memory / "api-acceptance.json")
        (repo / ".audit-harness/project.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "startup": {"command": "python server.py", "port": 8000},
                    "checks": [
                        {
                            "name": "fixture-check",
                            "command": (
                                "python -c 'import time; time.sleep(90)'"
                                if slow_check
                                else "python -c 'print(1)'"
                            ),
                        }
                    ],
                }
            )
        )
        git_env = {
            **self.env,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@local",
            "GIT_COMMITTER_EMAIL": "fixture@local",
        }
        for args in (["init"], ["add", "."], ["commit", "-m", "controlled reliability fixture"]):
            subprocess.run(["git", *args], cwd=repo, env=git_env, capture_output=True, check=True)
        response = self.http.post("/api/v1/projects", json={"name": name, "repo": str(repo)})
        response.raise_for_status()
        project = response.json()["data"]["project_id"]
        response = self.http.post(
            "/api/v1/audits",
            json={
                "project_id": project,
                "repo": str(repo),
                "requester_id": "reliability-fixture",
                "audit_mode": "full",
                "llm_policy": "disabled",
                "api_document_markdown": "# Health API",
            },
        )
        response.raise_for_status()
        data = response.json()["data"]
        assert data["status"] == "queued", data
        return data["audit_id"]

    def state(self, audit_id):
        response = self.http.get("/api/v1/audits/" + audit_id)
        response.raise_for_status()
        data = response.json()["data"]
        self.save("tasks/" + audit_id + ".json", data)
        return data

    def done(self, audit_id):
        data = self.state(audit_id)
        execution = data["summary"]["execution"]
        return (
            data
            if (
                data["status"]
                in {"passed", "failed", "error", "cancelled", "timed_out", "interrupted"}
                and not execution["worker_id"]
                and execution["cleanup"].get("status") == "passed"
            )
            else None
        )

    def running_container(self, audit_id):
        items = self.docker.containers.list(
            filters={"label": [self.filters["label"], "audit-harness.audit-id=" + audit_id]}
        )
        return bool(items)

    def check_report(self, audit_id):
        response = self.http.get(f"/api/v1/audits/{audit_id}/report")
        response.raise_for_status()
        report = response.json()["data"]
        self.save("reports/" + audit_id + ".json", report)
        return report

    def run_cases(self):
        if not self.only or "normal" in self.only:
            normal = self.create("normal")
            assert (
                self.state(normal)["status"] == "queued"
            )  # No Worker, even legacy sync flag is false.
            self.start_worker()
            data = self.wait(lambda: self.done(normal))
            self.record(
                "RUN-01",
                data["status"] == "passed"
                and data["summary"]["api_validation"]["passed_tests"] == 1,
                {"audit_id": normal, "state": data},
            )
            self.record(
                "RUN-03",
                data["summary"]["execution"]["claim_version"] == 1,
                {
                    "audit_id": normal,
                    "claims": data["summary"]["execution"]["claim_version"],
                    "database_claim_race": "tests/test_task_execution.py",
                },
            )
            self.check_report(normal)
            bad = self.create("bad", ok=False)
            data = self.wait(lambda: self.done(bad))
            self.record(
                "RUN-02",
                data["status"] == "failed"
                and data["summary"]["api_validation"]["failed_tests"] == 1,
                {"audit_id": bad},
            )
            self.record(
                "RETRY-02",
                data["status"] == "failed" and not data["summary"]["recovery"].get("attempts", []),
                {"audit_id": bad, "recovery": data["summary"]["recovery"]},
            )
        if not self.worker:
            self.start_worker()
        if not self.only or "concurrency" in self.only:
            ids = [self.create("concurrent-" + str(i)) for i in range(3)]
            observed = []
            peak = 0
            queued_with_two = False

            def finished():
                nonlocal peak, queued_with_two
                states = [self.state(i) for i in ids]
                active = sum(bool(s["summary"]["execution"]["worker_id"]) for s in states)
                peak = max(peak, active)
                queued_with_two |= active == 2 and any(s["status"] == "queued" for s in states)
                observed.append({"active": active, "states": [s["status"] for s in states]})
                return states if all(self.done(i) for i in ids) else None

            states = self.wait(finished, 95)
            refs = [s["summary"]["trusted_evidence"]["reference"]["attempt_id"] for s in states]
            self.record(
                "RUN-04",
                peak == 2
                and queued_with_two
                and len(set(refs)) == 3
                and all(s["status"] == "passed" for s in states),
                {
                    "ids": ids,
                    "peak": peak,
                    "queued_with_two": queued_with_two,
                    "observed": observed,
                },
            )
        if not self.only or "cancel" in self.only:
            self.stop_worker()
            queued = self.create("cancel-queued")
            self.http.post(f"/api/v1/audits/{queued}/cancel").raise_for_status()
            self.http.post(f"/api/v1/audits/{queued}/cancel").raise_for_status()
            data = self.state(queued)
            self.record(
                "STOP-01-queued",
                data["status"] == "cancelled" and not data["summary"]["execution"]["execution_id"],
                {"audit_id": queued},
            )
            self.start_worker()
            running = self.create("cancel-running", slow_check=True)
            self.wait(lambda: self.running_container(running), 20)
            began = time.monotonic()
            self.http.post(f"/api/v1/audits/{running}/cancel").raise_for_status()
            data = self.wait(lambda: self.done(running), 20)
            report = self.check_report(running)
            self.record(
                "STOP-01-running",
                data["status"] == "cancelled" and report["quality"]["gate"]["status"] != "pass",
                {"audit_id": running, "stop_seconds": time.monotonic() - began},
            )
        if not self.only or "timeout" in self.only:
            self.stop_worker()
            self.start_worker(WORKER_TASK_TIMEOUT_SECONDS="8")
            audit_id = self.create("timeout", slow_check=True)
            data = self.wait(lambda: self.done(audit_id), 25)
            self.record(
                "STOP-02", data["status"] == "timed_out", {"audit_id": audit_id, "state": data}
            )
            self.stop_worker()
            self.start_worker()
        if not self.only or "crash" in self.only:
            audit_id = self.create("crash", slow_check=True)
            self.wait(lambda: self.running_container(audit_id), 20)
            began = time.monotonic()
            self.stop_worker(force=True)
            self.start_worker()
            data = self.wait(lambda: self.done(audit_id), 25)
            self.record(
                "STOP-03",
                data["status"] == "interrupted"
                and data["summary"]["execution"]["claim_version"] == 1,
                {"audit_id": audit_id, "reap_seconds": time.monotonic() - began},
            )
        if not self.only or "retry" in self.only:
            audit_id = self.create("retry", startup_delay=6)
            data = self.wait(lambda: self.done(audit_id), 80)
            attempts = data["summary"].get("recovery", {}).get("attempts", [])
            self.record(
                "RETRY-01",
                data["status"] == "passed"
                and len(attempts) == 1
                and attempts[0]["result"] == "passed",
                {"audit_id": audit_id, "state": data},
            )

    def run(self):
        try:
            self.start_api()
            self.run_cases()
            self.completed = True
        except Exception as exc:
            self.record("INCOMPLETE", False, {"error": type(exc).__name__, "reason": str(exc)})
            raise
        finally:
            self.stop_worker()
            if self.api:
                self.api.terminate()
                self.api.wait(timeout=15)
            remaining = self.docker.containers.list(all=True, filters=self.filters)
            networks = self.docker.networks.list(filters=self.filters)
            self.record(
                "CLEANUP",
                not remaining and not networks,
                {"containers": [c.id for c in remaining], "networks": [n.id for n in networks]},
            )
            # In a failed fixture, clean only its own resources and retain the failure record above.
            for item in remaining:
                item.remove(force=True, v=True)
            for item in networks:
                item.remove()
            self.save(
                "summary.json",
                {
                    "checks": len(self.results),
                    "passed": sum(r["passed"] for r in self.results),
                    "failed": sum(not r["passed"] for r in self.results),
                    "duration_seconds": round(time.monotonic() - self.started, 2),
                    "completed": self.completed,
                    "fixture_sha256": hashlib.sha256(
                        (ROOT / "tests/fixtures/reliability/server.py").read_bytes()
                    ).hexdigest(),
                    "docker": self.docker.version()["Version"],
                    "python": sys.version.split()[0],
                },
            )
            for log in self.logs:
                log.close()
            self.http.close()
            self.docker.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--only",
        nargs="*",
        choices=["normal", "concurrency", "cancel", "timeout", "crash", "retry"],
    )
    args = parser.parse_args()
    verification = Verification(args.output, args.only)
    verification.run()
    return int(any(not row["passed"] for row in verification.results))


if __name__ == "__main__":
    raise SystemExit(main())
