"""Submit real audit jobs from an isolated evaluation server."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from eval.runner.common import ROOT, append_raw, now

API_REASONS = ("api_pass_rate", "api_test", "api_failed", "关键接口")


class AuditRunError(Exception):
    """The isolated audit server or one job could not finish."""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _snapshot(source: Path, dest: Path, drop_suite: bool) -> str:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    if drop_suite:
        suite = dest / ".audit-harness" / "tests" / "api-acceptance.json"
        if suite.exists():
            suite.unlink()
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "eval",
            "GIT_AUTHOR_EMAIL": "eval@local",
            "GIT_COMMITTER_NAME": "eval",
            "GIT_COMMITTER_EMAIL": "eval@local",
        }
    )
    subprocess.run(["git", "init"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=dest, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "eval snapshot"], cwd=dest, check=True, capture_output=True, env=env
    )
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=dest,
        check=True,
        capture_output=True,
        text=True,
    )
    return revision.stdout.strip()


def _replace_tree(source: Path, dest: Path) -> None:
    """Replace the worktree and drop a fixed suite, keeping the git root."""
    for child in list(dest.iterdir()):
        if child.name == ".git":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for item in source.iterdir():
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
    suite = dest / ".audit-harness" / "tests" / "api-acceptance.json"
    if suite.exists():
        suite.unlink()


def _commit(dest: Path, message: str) -> str:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "eval",
            "GIT_AUTHOR_EMAIL": "eval@local",
            "GIT_COMMITTER_NAME": "eval",
            "GIT_COMMITTER_EMAIL": "eval@local",
        }
    )
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True, capture_output=True)
    pending = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=dest, check=False)
    if pending.returncode != 0:
        subprocess.run(
            ["git", "commit", "-m", message], cwd=dest, check=True, capture_output=True, env=env
        )
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=dest,
        check=True,
        capture_output=True,
        text=True,
    )
    return revision.stdout.strip()


class IsolatedServer:
    """One audit-harness process with its own database and recovery budget."""

    def __init__(self, run_dir: Path, group: str, runtime_env: dict | None = None):
        self.run_dir = run_dir
        self.group = group
        self.base = run_dir / "server" / group
        self.port = _free_port()
        self.process: subprocess.Popen[str] | None = None
        self.log_handle = None
        self.worker = None
        self.worker_log = None
        self.runtime_env = runtime_env or {}
        allowed = {
            "DEFAULT_TIMEOUT_SECONDS",
            "SERVICE_STARTUP_TIMEOUT_SECONDS",
            "ACCEPTANCE_REQUEST_TIMEOUT_SECONDS",
            "WORKER_CONCURRENCY",
            "WORKER_TASK_TIMEOUT_SECONDS",
            "DEPENDENCY_IMAGES_ENABLED",
            "PYTHON_RUNTIME_IMAGES",
            "SANDBOX_ALLOWED_IMAGES",
            "COMPOSE_EXECUTOR_IMAGE",
        }
        if set(self.runtime_env) - allowed:
            raise AuditRunError("unsupported evaluation runtime setting")
        self.http = httpx.Client(trust_env=False, timeout=30)

    def __enter__(self) -> IsolatedServer:
        for name in ("workspace", "memory", "cache", "logs"):
            (self.base / name).mkdir(parents=True)
        database = self.base / "audit.db"
        env = {**os.environ, **self.runtime_env}
        env.update(
            {
                "DATABASE_URL": f"sqlite+aiosqlite:///{database}",
                "AUDIT_REPO_ROOT": str(self.run_dir),
                "WORKSPACE_ROOT": str(self.base / "workspace"),
                "RECOVERY_MEMORY_ROOT": str(self.base / "memory"),
                "TEST_SUITE_CACHE_ROOT": str(self.base / "cache"),
                "LOG_DIR": str(self.base / "logs"),
                "LOCAL_ACCESS_ROOT": str(self.base / "access"),
                "TRUSTED_EVIDENCE_ROOT": str(self.base / "evidence"),
                "WORKER_CONCURRENCY": "1",
                "WORKER_TASK_TIMEOUT_SECONDS": env.get("WORKER_TASK_TIMEOUT_SECONDS", "900"),
            }
        )
        if self.group != "document_generated":
            env["LLM_API_KEY"] = ""
            env["LLM_MODEL"] = ""
        if self.group == "recovery_off":
            env["RECOVERY_BASE_RETRY_COUNT"] = "0"
            env["RECOVERY_HIGH_EXTRA_RETRY_COUNT"] = "0"
        elif self.group == "recovery_on":
            env["RECOVERY_BASE_RETRY_COUNT"] = "1"
            env["RECOVERY_HIGH_EXTRA_RETRY_COUNT"] = "1"
            env["RECOVERY_HARD_MAX_ATTEMPTS"] = "2"
        log_path = self.base / "server.log"
        self.log_handle = log_path.open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "app.server", "--port", str(self.port)],
            cwd=ROOT,
            env=env,
            stdout=self.log_handle,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise AuditRunError(self._output())
            try:
                response = self.http.get(f"http://127.0.0.1:{self.port}/health", timeout=2)
                if response.status_code == 200:
                    import sqlite3

                    from app.security.access import LocalAccess
                    from eval.runner.common import write_json

                    self.http.headers["Authorization"] = (
                        "Bearer " + LocalAccess(self.base / "access").token()
                    )
                    with sqlite3.connect(database) as connection:
                        counts = {
                            table: connection.execute("SELECT count(*) FROM " + table).fetchone()[0]
                            for table in (
                                "project_recovery_memories",
                                "cross_recovery_experience",
                                "cross_recovery_candidates",
                                "recovery_outcomes",
                            )
                        }
                    write_json(self.base / "initial-memory.json", counts)
                    if any(counts.values()):
                        raise AuditRunError("evaluation memory must start empty")
                    write_json(
                        self.base / "runtime-settings.json",
                        {
                            "runtime_overrides": self.runtime_env,
                            "worker_concurrency": 1,
                            "recovery_base_retry_count": env.get("RECOVERY_BASE_RETRY_COUNT"),
                            "recovery_high_extra_retry_count": env.get(
                                "RECOVERY_HIGH_EXTRA_RETRY_COUNT"
                            ),
                            "recovery_hard_max_attempts": env.get("RECOVERY_HARD_MAX_ATTEMPTS"),
                        },
                    )
                    self.worker_log = (self.base / "worker.log").open("w", encoding="utf-8")
                    self.worker = subprocess.Popen(
                        [sys.executable, "-m", "app.worker"],
                        cwd=ROOT,
                        env=env,
                        stdout=self.worker_log,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    return self
            except httpx.HTTPError:
                time.sleep(0.2)
        raise AuditRunError(self._output() or "isolated audit server did not start")

    def __exit__(self, *_args: object) -> None:
        if self.worker and self.worker.poll() is None:
            self.worker.terminate()
            try:
                self.worker.wait(timeout=35)
            except subprocess.TimeoutExpired:
                self.worker.kill()
                self.worker.wait(timeout=5)
        if self.worker_log:
            self.worker_log.close()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self.log_handle:
            self.log_handle.close()
        self.http.close()

    def _output(self) -> str:
        if self.log_handle:
            self.log_handle.flush()
        log_path = self.base / "server.log"
        if not log_path.exists():
            return ""
        return log_path.read_text(encoding="utf-8")[-4000:]

    def submit(
        self,
        repo: Path,
        document: str,
        timeout_seconds: int,
        project_id: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if project_id is None:
            project = self.http.post(
                f"http://127.0.0.1:{self.port}/api/v1/projects",
                json={"name": repo.name, "repo": str(repo)},
                timeout=30,
            )
            if project.status_code >= 400:
                raise AuditRunError(project.text[:2000])
            project_id = project.json()["data"]["project_id"]
            policy = self.http.post(
                f"http://127.0.0.1:{self.port}/api/v1/projects/{project_id}/policy",
                json={},
                timeout=30,
            )
            if policy.status_code >= 400:
                raise AuditRunError(policy.text[:2000])
        response = self.http.post(
            f"http://127.0.0.1:{self.port}/api/v1/audits",
            json={
                "requester_id": "topic1-eval",
                "project_id": project_id,
                "repo": str(repo),
                "audit_mode": "full",
                "llm_policy": "disabled",
                "api_document_markdown": document,
            },
            timeout=30,
        )
        if response.status_code >= 400:
            raise AuditRunError(response.text[:2000])
        audit_id = response.json()["data"]["audit_id"]
        deadline = time.monotonic() + timeout_seconds
        status = "queued"
        while time.monotonic() < deadline:
            current = self.http.get(f"http://127.0.0.1:{self.port}/api/v1/audits/{audit_id}")
            status = current.json()["data"]["status"]
            data = current.json()["data"]
            execution = (data.get("summary") or {}).get("execution") or {}
            if (
                status not in {"queued", "running", "retrying"}
                and not execution.get("worker_id")
                and execution.get("cleanup", {}).get("status") in {"passed", "failed"}
            ):
                response = self.http.get(
                    f"http://127.0.0.1:{self.port}/api/v1/audits/{audit_id}/report"
                )
                response.raise_for_status()
                return audit_id, response.json()["data"]
            if self.worker and self.worker.poll() is not None:
                raise AuditRunError("isolated evaluation Worker stopped unexpectedly")
            time.sleep(2)
        raise AuditRunError(f"audit {audit_id} stayed {status}")

    def register(self, repo: Path) -> str:
        project = self.http.post(
            f"http://127.0.0.1:{self.port}/api/v1/projects",
            json={"name": repo.name, "repo": str(repo)},
            timeout=30,
        )
        if project.status_code >= 400:
            raise AuditRunError(project.text[:2000])
        project_id = project.json()["data"]["project_id"]
        policy = self.http.post(
            f"http://127.0.0.1:{self.port}/api/v1/projects/{project_id}/policy",
            json={},
            timeout=30,
        )
        if policy.status_code >= 400:
            raise AuditRunError(policy.text[:2000])
        return project_id

    def pin_baseline(self, project_id: str, audit_id: str) -> None:
        response = self.http.post(
            f"http://127.0.0.1:{self.port}/api/v1/projects/{project_id}/baseline",
            json={"audit_id": audit_id},
            timeout=30,
        )
        if response.status_code >= 400:
            raise AuditRunError(response.text[:2000])


def _acceptance_tests(report: dict[str, Any]) -> list[dict[str, Any]]:
    path = report.get("artifacts", {}).get("acceptance_result_json")
    if path and Path(path).exists():
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return payload.get("tests", [])
    for step in report.get("steps", []):
        if step["name"] == "api_acceptance" and step.get("stdout_tail", "").startswith("{"):
            try:
                return json.loads(step["stdout_tail"].splitlines()[0]).get("tests", [])
            except json.JSONDecodeError:
                return []
    return []


def _check_signature(test: dict[str, Any]) -> tuple[Any, ...]:
    """Identity of a check: method, status, path shape, and assertions. Names are ignored."""
    path = re.sub(r"\{\{.*?\}\}", "{}", str(test.get("path") or ""))
    assertions = tuple(
        sorted(
            (
                item.get("path"),
                item.get("operator"),
                item.get("expected"),
            )
            for item in (test.get("assertions") or [])
            if isinstance(item, dict)
        )
    )
    return (test.get("method"), test.get("expected_status"), path, assertions)


def _load_preset_tests(case: dict[str, Any]) -> list[dict[str, Any]]:
    source = case.get("source_dir")
    if not source:
        return []
    path = ROOT / source / ".audit-harness" / "tests" / "api-acceptance.json"
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    tests = payload.get("tests") or []
    return [item for item in tests if isinstance(item, dict)]


def _generated_suite(report: dict[str, Any]) -> list[dict[str, Any]]:
    path = (report.get("artifacts") or {}).get("acceptance_suite_json")
    if not path or not Path(path).is_file():
        return []
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    tests = payload.get("tests") or []
    return [item for item in tests if isinstance(item, dict)]


def _generated_preset(
    results: dict[str, dict[str, Any]],
    generated: list[dict[str, Any]],
    preset_test: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Find the executed test that performs the same check as the preset."""
    if preset_test is None:
        return None
    target = _check_signature(preset_test)
    for item in generated:
        if _check_signature(item) != target:
            continue
        found = results.get(str(item.get("id")))
        if found is not None:
            return found
    return None


def _judge(
    report: dict[str, Any],
    preset: list[str],
    preset_tests: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    quality = report.get("quality", {})
    gate = quality.get("gate", {})
    metrics = quality.get("metrics", {})
    tests = {item["test_id"]: item for item in _acceptance_tests(report)}
    defined = {item.get("id"): item for item in (preset_tests or [])}
    generated = _generated_suite(report)
    failures = []
    executed = True
    for test_id in preset:
        item = tests.get(test_id) or _generated_preset(tests, generated, defined.get(test_id))
        if item is None:
            executed = False
            continue
        failure_text = " ".join(item.get("failures") or [])
        if failure_text.startswith("blocked dependency") or failure_text.startswith(
            "missing dependency"
        ):
            executed = False
            continue
        if not item.get("passed"):
            failures.append(test_id)
    assertion_failures = [item["test_id"] for item in tests.values() if not item.get("passed")]
    reasons = gate.get("blocking_reasons") or []
    unrelated = bool(metrics.get("review_high_count")) or not metrics.get("service_started", True)
    unrelated = unrelated or not metrics.get("dependency_ready", True)
    if reasons and not any(token in " ".join(reasons) for token in API_REASONS):
        unrelated = True
    recovery = report.get("recovery") or {}
    return {
        "gate_status": gate.get("status"),
        "preset_failures": failures,
        "preset_executed": executed,
        "assertion_failures": assertion_failures,
        "unrelated_block": unrelated and gate.get("status") == "fail",
        "review_high_count": metrics.get("review_high_count", 0),
        "actual_category": (recovery.get("decision") or {}).get("category"),
        "attempt_count": len(recovery.get("attempts") or []),
        "initial_failed": (recovery.get("decision") or {}).get("reason")
        != "initial acceptance passed",
        "final_passed": any(
            step["name"].startswith("api_acceptance") and step["status"] == "passed"
            for step in report.get("steps", [])
        ),
        "blocking_reasons": reasons,
    }


def _copy_report(
    run_dir: Path, case_id: str, group: str, audit_id: str, report: dict[str, Any]
) -> None:
    destination = run_dir / "artifacts" / f"{group}-{case_id}-{audit_id}"
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _record_audit(
    run_dir: Path,
    group: str,
    case: dict[str, Any],
    *,
    role: str,
    started: float,
    audit_id: str,
    revision: str,
    report: dict[str, Any],
) -> None:
    _copy_report(run_dir, case["case_id"], group, audit_id, report)
    judged = _judge(report, case.get("preset_assertions") or [], _load_preset_tests(case))
    append_raw(
        run_dir,
        {
            "case_id": case["case_id"],
            "group": group,
            "attempt": 1,
            "status": "completed",
            "audit_id": audit_id,
            "revision": revision,
            "role": role,
            "kind": case.get("kind"),
            "oracle": case.get("oracle", "expressible"),
            "started_at": now(),
            "ended_at": now(),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error": None,
            **judged,
        },
    )


def _run_pinned_delivery(
    run_dir: Path,
    experiment: dict[str, Any],
    cases: list[dict[str, Any]],
    group: dict[str, Any],
    server: IsolatedServer,
) -> None:
    """Audit one project: inconclusive correct version, then the baselined rerun and defects."""
    for case in cases:
        if case.get("submit_to_audit"):
            continue
        append_raw(
            run_dir,
            {
                "case_id": case["case_id"],
                "group": group["name"],
                "attempt": 1,
                "status": "unsubmitted",
                "oracle": case.get("oracle"),
                "started_at": now(),
                "ended_at": now(),
                "duration_ms": 0,
            },
        )
    correct = next(
        case for case in cases if case.get("role") == "correct" and case.get("submit_to_audit")
    )
    defects = [
        case for case in cases if case.get("role") == "defect" and case.get("submit_to_audit")
    ]
    repo = run_dir / "snapshots" / group["name"] / "shared"
    source = ROOT / correct["source_dir"]
    document = (source / "API.md").read_text(encoding="utf-8")
    timeout = int(experiment.get("timeout_seconds") or 900)
    print(f"audit {group['name']} {correct['case_id']} pre_baseline", flush=True)
    started = time.monotonic()
    revision = _snapshot(source, repo, drop_suite=True)
    project_id = server.register(repo)
    audit_id, report = server.submit(repo, document, timeout, project_id)
    _record_audit(
        run_dir,
        group["name"],
        correct,
        role="pre_baseline",
        started=started,
        audit_id=audit_id,
        revision=revision,
        report=report,
    )
    server.pin_baseline(project_id, audit_id)
    print(f"audit {group['name']} {correct['case_id']} baselined", flush=True)
    started = time.monotonic()
    revision = _commit(repo, "baseline rerun")
    audit_id, report = server.submit(repo, document, timeout, project_id)
    baselined = dict(correct)
    baselined["case_id"] = f"{correct['case_id']}_baselined"
    _record_audit(
        run_dir,
        group["name"],
        baselined,
        role="correct",
        started=started,
        audit_id=audit_id,
        revision=revision,
        report=report,
    )
    for case in defects:
        print(f"audit {group['name']} {case['case_id']}", flush=True)
        started = time.monotonic()
        _replace_tree(ROOT / case["source_dir"], repo)
        revision = _commit(repo, case["case_id"])
        audit_id, report = server.submit(repo, document, timeout, project_id)
        _record_audit(
            run_dir,
            group["name"],
            case,
            role="defect",
            started=started,
            audit_id=audit_id,
            revision=revision,
            report=report,
        )


def run_audit_cases(
    run_dir: Path,
    experiment: dict[str, Any],
    cases: list[dict[str, Any]],
    *,
    mode: str,
) -> None:
    from app.core.config import get_settings

    if mode == "document_generated" and not (
        get_settings().llm_api_key and get_settings().llm_model
    ):
        for case in cases:
            append_raw(
                run_dir,
                {
                    "case_id": case["case_id"],
                    "group": "document_generated",
                    "attempt": 1,
                    "status": "not_executed" if case["submit_to_audit"] else "unsubmitted",
                    "role": case.get("role"),
                    "oracle": case.get("oracle"),
                    "reason": "没有配置文档解析模型"
                    if case["submit_to_audit"]
                    else "当前验收器表达不了该版本",
                    "started_at": now(),
                    "ended_at": now(),
                    "duration_ms": 0,
                },
            )
        return
    groups = experiment["groups"]
    for group in groups:
        with IsolatedServer(run_dir, group["name"], experiment.get("runtime_env")) as server:
            if experiment.get("pin_baseline") and group["mode"] == "document_generated":
                _run_pinned_delivery(run_dir, experiment, cases, group, server)
                continue
            for case in cases:
                started = time.monotonic()
                if experiment["suite"] == "delivery" and not case["submit_to_audit"]:
                    append_raw(
                        run_dir,
                        {
                            "case_id": case["case_id"],
                            "group": group["name"],
                            "attempt": 1,
                            "status": "unsubmitted",
                            "oracle": case["oracle"],
                            "started_at": now(),
                            "ended_at": now(),
                            "duration_ms": 0,
                        },
                    )
                    continue
                print(f"audit {group['name']} {case['case_id']}", flush=True)
                source = ROOT / case["source_dir"]
                snapshot = run_dir / "snapshots" / group["name"] / case["case_id"]
                try:
                    revision = _snapshot(
                        source,
                        snapshot,
                        drop_suite=group["mode"] == "document_generated",
                    )
                    document = (source / "API.md").read_text(encoding="utf-8")
                    audit_id, report = server.submit(
                        snapshot,
                        document,
                        int(experiment.get("timeout_seconds") or 900),
                    )
                    _copy_report(run_dir, case["case_id"], group["name"], audit_id, report)
                    judged = _judge(
                        report, case.get("preset_assertions") or [], _load_preset_tests(case)
                    )
                    append_raw(
                        run_dir,
                        {
                            "case_id": case["case_id"],
                            "group": group["name"],
                            "attempt": 1,
                            "status": "completed",
                            "audit_id": audit_id,
                            "revision": revision,
                            "role": case.get("role"),
                            "kind": case.get("kind"),
                            "oracle": case.get("oracle", "expressible"),
                            "started_at": now(),
                            "ended_at": now(),
                            "duration_ms": int((time.monotonic() - started) * 1000),
                            "error": None,
                            **judged,
                        },
                    )
                except (
                    OSError,
                    subprocess.CalledProcessError,
                    AuditRunError,
                    httpx.HTTPError,
                ) as exc:
                    append_raw(
                        run_dir,
                        {
                            "case_id": case["case_id"],
                            "group": group["name"],
                            "attempt": 1,
                            "status": "error",
                            "role": case.get("role"),
                            "kind": case.get("kind"),
                            "oracle": case.get("oracle"),
                            "error": str(exc)[:2000],
                            "started_at": now(),
                            "ended_at": now(),
                            "duration_ms": int((time.monotonic() - started) * 1000),
                        },
                    )
