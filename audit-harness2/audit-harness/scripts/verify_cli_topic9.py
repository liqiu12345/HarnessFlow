#!/usr/bin/env python3
"""Four bounded CLI tasks with one real suite generation and isolated managed services."""

# ruff: noqa: E402
import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import docker
from app.cli.client import HarnessHttpClient
from app.core.config import Settings, get_settings
from app.execution.context import instance_id
from app.projects.onboarding import git


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n")


def hashes():
    return {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted((ROOT / "app").rglob("*.py"))
    }


class Verification:
    def __init__(self, run, prepared_from=None, remaining=False):
        self.run = run.resolve()
        self.run.mkdir(parents=True, exist_ok=False)
        self.repo = self.run / "repos/example-api"
        self.repo.mkdir(parents=True)
        (self.repo / "sub").mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        initial = get_settings()
        self.child_env = {
            **os.environ,
            "DATABASE_URL": f"sqlite+aiosqlite:///{self.run / 'state/audit.db'}",
            "WORKSPACE_ROOT": str(self.run / "state/jobs"),
            "TRUSTED_EVIDENCE_ROOT": str(self.run / "state/evidence"),
            "LOCAL_ACCESS_ROOT": str(self.run / "state/access"),
            "TEST_SUITE_CACHE_ROOT": str(self.run / "state/cache"),
            "RECOVERY_MEMORY_ROOT": str(self.run / "state/memory"),
            "LOG_DIR": str(self.run / "state/logs"),
            "AUDIT_REPO_ROOT": str(self.run / "repos"),
            "LOCAL_PORT": str(self.port),
            "LOCAL_HOST": "127.0.0.1",
            "LOG_REQUEST_BODY": "false",
            "LOG_RESPONSE_BODY": "false",
            "LOG_LLM_CONTENT": "false",
            "LLM_API_KEY": initial.llm_api_key,
            "LLM_MODEL": initial.llm_model,
            "LLM_BASE_URL": initial.llm_base_url,
            "LLM_TIMEOUT_SECONDS": "45",
            "WORKER_TASK_TIMEOUT_SECONDS": "100",
            "DEFAULT_TIMEOUT_SECONDS": "60",
            "WORKER_POLL_SECONDS": "0.2",
            "WORKER_CLEANUP_SECONDS": "12",
            "SERVICE_STARTUP_TIMEOUT_SECONDS": "10",
            "WORKER_CONCURRENCY": "1",
            "DEPENDENCY_IMAGES_ENABLED": "true",
            "PYTHON_RUNTIME_IMAGES": "3.11=audit-harness/python-basic:3.11",
            "SANDBOX_ALLOWED_IMAGES": "audit-harness/python-basic:3.11",
            "COMPOSE_EXECUTOR_IMAGE": "audit-harness/python-basic:3.11",
            "NO_PROXY": "*",
        }
        if prepared_from:
            import shutil

            shutil.copytree(prepared_from / "state/cache", self.run / "state/cache")
            self.child_env["LLM_API_KEY"] = ""
        self.remaining = remaining
        self.prepared_from = prepared_from
        self.child_env.pop("AUDIT_HARNESS_SERVER", None)
        self.client = HarnessHttpClient(
            f"http://127.0.0.1:{self.port}", access_root=self.run / "state/access"
        )
        self.settings = Settings(
            _env_file=None,
            database_url=self.child_env["DATABASE_URL"],
            workspace_root=self.run / "state/jobs",
            local_access_root=self.run / "state/access",
        )
        self.filters = {"label": "audit-harness.instance=" + instance_id(self.settings)}
        self.docker = docker.from_env(timeout=10)
        self.entry = Path(sys.executable).parent / "audit-harness"
        self.counter = 0
        self.checks = []
        self.tasks = []
        self.started = time.monotonic()
        self.original_app = (
            "from fastapi import FastAPI\n\n"
            "app = FastAPI()\n\n\n"
            '@app.get("/health")\ndef health():\n    return {"status": "ok"}\n'
        )
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_health.py").write_text(
            "from app import health\n\n\ndef test_health():\n"
            '    assert health() == {"status": "ok"}\n'
        )
        (self.repo / "app.py").write_text(self.original_app)
        (self.repo / "requirements.txt").write_bytes(
            (ROOT / "eval/fixtures/projects/recovery/slow_start/requirements.txt").read_bytes()
        )
        (self.repo / "API.md").write_text(
            '# Health API\n\nGET /health\n\nSuccess: HTTP 200. JSON object: {"status":"ok"}. '
            "The status field is required and has type string. "
            "No authentication, no write requests.\n"
        )
        subprocess.run(
            ["git", "init", "-b", "main"], cwd=self.repo, check=True, capture_output=True
        )
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=CLI Test",
            "-c",
            "user.email=cli@local",
            "commit",
            "-m",
            "initial",
        )
        save(self.run / "source-hashes.json", hashes())
        save(
            self.run / "conditions.json",
            {
                "model": initial.llm_model,
                "configured": bool(initial.llm_api_key),
                "tasks": 4,
                "concurrency": 1,
                "generation_call_limit": 1,
                "service_port": self.port,
                "task_timeout": 100,
                "readiness_timeout": 10,
                "fixture_sha256": hashlib.sha256(self.original_app.encode()).hexdigest(),
            },
        )

    def record(self, name, passed, detail=None):
        self.checks.append({"check": name, "passed": bool(passed), "detail": detail})
        save(self.run / "checks.json", self.checks)
        print(name, "PASS" if passed else "FAIL", flush=True)
        if not passed:
            raise RuntimeError(name + " failed; see " + str(self.run))

    def command(self, *args, expected=(0,), timeout=130):
        self.counter += 1
        log = self.run / f"command-{self.counter:02d}"
        result = subprocess.run(
            [str(self.entry), *args],
            cwd=self.repo / "sub",
            env=self.child_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        log.with_suffix(".stdout").write_text(result.stdout)
        log.with_suffix(".stderr").write_text(result.stderr)
        save(log.with_suffix(".json"), {"arguments": args, "exit_code": result.returncode})
        if result.returncode not in expected:
            raise RuntimeError(
                f"CLI command {self.counter} returned {result.returncode}; inspect its saved stderr"
            )
        try:
            return json.loads(result.stdout)
        except ValueError:
            return result.stdout

    def wait(self, audit_id, terminal=True, timeout=100):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            state = self.client.get_status(audit_id)
            execution = state.get("summary", {}).get("execution", {})
            finished = state["status"] in {
                "passed",
                "failed",
                "error",
                "cancelled",
                "timed_out",
                "interrupted",
            }
            if (
                terminal
                and finished
                and not execution.get("worker_id")
                and execution.get("cleanup", {}).get("status") in {"passed", "failed"}
            ):
                report = self.client.get_report(audit_id)
                save(self.run / (audit_id + ".report.json"), report)
                self.tasks.append(report)
                return report
            time.sleep(0.2)
        raise RuntimeError("task deadline exhausted: " + audit_id)

    def suite_ok(self, report):
        api = report["api_validation"]
        return (
            report["status"] == "passed"
            and api["executed"]
            and api["passed_tests"] == api["generated_tests"]
            and api["generated_tests"] > 0
            and report["trusted_evidence"]["state"] == "verified"
        )

    def stop_worker(self):
        managed = next((self.run / "state/access/services").glob("*/managed.json"))
        value = json.loads(managed.read_text())
        os.kill(value["processes"]["worker"]["pid"], signal.SIGTERM)
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if not self.client._request("GET", "/api/v1/projects/local/status")["worker_active"]:
                return
            time.sleep(0.1)
        raise RuntimeError("test Worker did not stop")

    def verify(self):
        self.command(
            "init",
            "--startup-command",
            "python -m uvicorn app:app --host 0.0.0.0 --port 8000",
            "--port",
            "8000",
            "--document",
            "API.md",
            "--generate-suite",
            "--yes",
            "--no-input",
            "--json",
        )
        self.record(
            "first_init_generates_valid_suite_from_subdirectory",
            (self.repo / ".audit-harness/project.json").is_file()
            and (self.repo / ".audit-harness/tests/api-acceptance.json").is_file(),
        )
        check = self.command("check", "--json")
        self.record("check_does_not_start_project", check["environment_started"] is False)
        # Stop this owned instance before removing the provider key from the task
        # runtime: subsequent change reviews cannot make extra model calls.
        self.command("service", "stop", "--json", timeout=45)
        self.child_env.update(LLM_API_KEY="", LLM_MODEL="")
        if self.remaining:
            first_id, branch = "", {"audit_id": ""}
            self.command("service", "start", "--json")
        else:
            result = self.command(
                "run",
                "--full",
                "--exclude-untracked",
                "--yes",
                "--no-input",
                "--json",
                "--timeout",
                "100",
                expected=(0, 1, 5),
            )
            save(self.run / "CLI-01.report.json", result)
            self.tasks.append(result)
            self.record(
                "CLI-01_full_uses_generated_suite",
                self.suite_ok(result),
                result["quality"]["gate"]["status"],
            )
            first_id = result["audit_id"]
            git(self.repo, "checkout", "-b", "feature")
            (self.repo / "app.py").write_text(self.original_app + "\n# committed feature\n")
            git(self.repo, "add", "app.py")
            git(
                self.repo,
                "-c",
                "user.name=CLI Test",
                "-c",
                "user.email=cli@local",
                "commit",
                "-m",
                "feature",
            )
            branch = self.command(
                "run",
                "--branch",
                "--base",
                "main",
                "--yes",
                "--no-input",
                "--json",
                "--timeout",
                "100",
                expected=(0, 1, 5),
            )
            self.tasks.append(branch)
            save(self.run / "CLI-02.report.json", branch)
            self.record(
                "CLI-02_branch_base_and_suite_reuse",
                self.suite_ok(branch)
                and branch["base_commit"] == git(self.repo, "rev-parse", "main")
                and not branch["code_review"]["llm_review"]["enabled"],
            )
        (self.repo / "app.py").write_text(self.original_app + "\n# staged feature\n")
        git(self.repo, "add", "app.py")
        (self.repo / "app.py").write_text(
            self.original_app + "\n# staged feature\n# unstaged feature\n"
        )
        (self.repo / "extra.py").write_text("NEW_FILE = True\n")
        index = (self.repo / ".git/index").read_bytes()
        selected = (self.repo / "app.py").read_bytes()
        self.stop_worker()
        detached = self.command(
            "run",
            "--worktree",
            "--include-untracked",
            "--yes",
            "--no-input",
            "--json",
            "--detach",
            "--server",
            self.client.server,
        )
        queued = self.client.get_status(detached["audit_id"])
        self.record("CLI-03_snapshot_fixed_while_queued", queued["status"] == "queued")
        (self.repo / "app.py").write_text(
            'raise RuntimeError("post-queue mutation must not execute")\n'
        )
        self.command("service", "start", "--json")
        worktree = self.wait(detached["audit_id"])
        save(self.run / "CLI-03.report.json", worktree)
        selected_hash = hashlib.sha256(selected).hexdigest()
        self.record(
            "CLI-03_worktree_files_and_immutable_input",
            self.suite_ok(worktree)
            and worktree["input_manifest"]["files"]["app.py"]["sha256"] == selected_hash
            and "extra.py" in worktree["input_manifest"]["files"]
            and index == (self.repo / ".git/index").read_bytes(),
        )
        latest = self.command("status", "--json")
        self.record("project_latest_task", latest["audit_id"] == detached["audit_id"])
        export = self.run / "exported-report.md"
        self.command("report", "--output", str(export), "--json")
        self.record("report_export", export.is_file() and export.stat().st_size > 0)
        events = self.command("logs", "--json")
        self.record(
            "task_events_available",
            events["audit_id"] == detached["audit_id"] and len(events["events"]) > 0,
        )
        (self.repo / "app.py").write_text(
            "import time\n\nfrom fastapi import FastAPI, Request\n\napp = FastAPI()\n\n\n"
            '@app.get("/health")\ndef health(request: Request = None):\n'
            '    if request is not None:\n        time.sleep(20)\n    return {"status": "ok"}\n'
        )
        out = (self.run / "tracking.stdout").open("w")
        err = (self.run / "tracking.stderr").open("w")
        follower = subprocess.Popen(
            [
                str(self.entry),
                "run",
                "--full",
                "--include-untracked",
                "--yes",
                "--no-input",
                "--json",
                "--timeout",
                "100",
            ],
            cwd=self.repo,
            env=self.child_env,
            stdout=out,
            stderr=err,
        )
        try:
            end = time.monotonic() + 50
            current_id = None
            while time.monotonic() < end:
                pid = self.client.register_project(self.repo)["project_id"]
                current_id = self.client.latest(pid).get("audit_id")
                if current_id and current_id not in {
                    first_id,
                    branch["audit_id"],
                    detached["audit_id"],
                }:
                    containers = self.docker.containers.list(
                        filters={"label": "audit-harness.audit-id=" + current_id}
                    )
                    if any(c.name.endswith("-app") for c in containers):
                        break
                if follower.poll() is not None:
                    raise RuntimeError("tracking process exited before runtime wait")
                time.sleep(0.2)
            else:
                raise RuntimeError("cancel fixture did not start")
            follower.send_signal(signal.SIGINT)
            code = follower.wait(timeout=10)
            self.record(
                "CLI-04_interrupt_does_not_cancel",
                code == 130 and self.client.get_status(current_id)["status"] == "running",
            )
            self.command("cancel", "--json")
            cancelled = self.wait(current_id, timeout=35)
            save(self.run / "CLI-04.report.json", cancelled)
            self.record(
                "CLI-04_explicit_cancel_and_cleanup",
                cancelled["status"] == "cancelled"
                and cancelled["execution"]["cleanup"]["status"] == "passed",
            )
        finally:
            if follower.poll() is None:
                follower.terminate()
                follower.wait(timeout=10)
            out.close()
            err.close()
        self.record(
            "source_unchanged_during_acceptance",
            hashes() == json.loads((self.run / "source-hashes.json").read_text()),
        )
        self.record("selected_task_count", len(self.tasks) == (2 if self.remaining else 4))

    def finish(self):
        try:
            self.command("service", "stop", "--json", timeout=45)
        finally:
            resources = {
                "containers": [
                    c.id for c in self.docker.containers.list(all=True, filters=self.filters)
                ],
                "networks": [n.id for n in self.docker.networks.list(filters=self.filters)],
                "volumes": [v.name for v in self.docker.volumes.list(filters=self.filters)],
            }
            processes = self.command("service", "status", "--json")
            cleanup = {
                "resources": resources,
                "managed_processes": processes["managed"],
                "passed": not any(resources.values()) and not any(processes["managed"].values()),
            }
            save(self.run / "cleanup.json", cleanup)
            calls = 0
            logs = self.run / "state/logs"
            for path in logs.glob("*.log"):
                calls += path.read_text(errors="replace").count("LLM_REQUEST |")
            save(
                self.run / "summary.json",
                {
                    "checks": self.checks,
                    "completed_tasks": len(self.tasks),
                    "real_model_calls": calls,
                    "preparation_from": str(self.prepared_from) if self.prepared_from else None,
                    "real_model_calls_in_preparation": json.loads(
                        (self.prepared_from / "summary.json").read_text()
                    )["real_model_calls"]
                    if self.prepared_from
                    else 0,
                    "duration_seconds": round(time.monotonic() - self.started, 3),
                    "cleanup": cleanup["passed"],
                },
            )
            self.docker.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--prepared-from", type=Path)
    parser.add_argument("--remaining", action="store_true")
    args = parser.parse_args()
    output = args.output or ROOT / "eval/results" / (
        "cli_topic9-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    test = Verification(output, args.prepared_from, args.remaining)
    print(test.run, flush=True)
    try:
        test.verify()
    finally:
        test.finish()
    print((test.run / "summary.json").read_text(), flush=True)


if __name__ == "__main__":
    main()
