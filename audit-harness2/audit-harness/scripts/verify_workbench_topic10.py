#!/usr/bin/env python3
"""One installed-package CLI/browser audit; all resources scoped to this verification."""

import argparse
import json
import os
import pty
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="audit-workbench-")).resolve()
    installed = scratch / "installed"
    installed.mkdir()
    repo = scratch / "repos/sample"
    repo.mkdir(parents=True)
    state = scratch / "state"
    state.mkdir()
    invitation_file = scratch / "browser-invitation"
    wheel = ROOT / "dist/audit_harness-0.1.0-py3-none-any.whl"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--target",
            str(installed),
            str(wheel),
        ],
        check=True,
        capture_output=True,
    )
    assert (installed / "app/web/static/index.html").is_file()
    assert list((installed / "app/web/static/assets").glob("*.js"))
    # Use a fresh port; no operation touches the user's normal local service.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "PYTHONPATH": str(installed),
        "DATABASE_URL": f"sqlite+aiosqlite:///{state / 'audit.db'}",
        "WORKSPACE_ROOT": str(state / "jobs"),
        "TRUSTED_EVIDENCE_ROOT": str(state / "evidence"),
        "LOCAL_ACCESS_ROOT": str(state / "access"),
        "TEST_SUITE_CACHE_ROOT": str(state / "cache"),
        "RECOVERY_MEMORY_ROOT": str(state / "recovery"),
        "LOG_DIR": str(state / "logs"),
        "AUDIT_REPO_ROOT": str(scratch / "repos"),
        "LOCAL_PORT": str(port),
        "LOCAL_ALLOWED_ORIGINS": json.dumps([server]),
        "WORKER_POLL_SECONDS": "0.2",
        "WORKER_TASK_TIMEOUT_SECONDS": "100",
        "WORKER_CLEANUP_SECONDS": "12",
        "DEFAULT_TIMEOUT_SECONDS": "45",
        "SERVICE_STARTUP_TIMEOUT_SECONDS": "8",
        "PYTHON_RUNTIME_IMAGES": "3.11=audit-harness/python-basic:3.11",
        "SANDBOX_ALLOWED_IMAGES": "audit-harness/python-basic:3.11",
        "LLM_API_KEY": "",
        "LLM_MODEL": "",
        "LOG_LLM_CONTENT": "false",
        "LOG_REQUEST_BODY": "false",
        "LOG_RESPONSE_BODY": "false",
        "NO_PROXY": "*",
    }
    env.pop("AUDIT_HARNESS_SERVER", None)
    (repo / "sample.py").write_text("""import json
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
""")
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Workbench",
            "-c",
            "user.email=workbench@local",
            "commit",
            "-m",
            "sample",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    materials = repo / ".audit-harness"
    (materials / "tests").mkdir(parents=True)
    save(
        materials / "project.json",
        {
            "version": 1,
            "runtime": {"language": "python", "version": "3.11"},
            "startup": {"command": "python sample.py", "port": 8000},
            "environment": {"mode": "temporary"},
            "checks": [{"name": "syntax", "command": "python -m compileall -q sample.py"}],
            "acceptance": {"suite": ".audit-harness/tests/api-acceptance.json"},
        },
    )
    save(
        materials / "tests/api-acceptance.json",
        {
            "id": "workbench",
            "tests": [
                {
                    "id": "health",
                    "name": "GET /health",
                    "method": "GET",
                    "path": "/health",
                    "expected_status": 200,
                    "category": "happy_path",
                    "assertions": [{"path": "status", "operator": "equals", "expected": "ok"}],
                }
            ],
        },
    )
    manager_code = (
        "from app.cli.client import HarnessHttpClient; "
        "from app.cli.service_manager import ServiceManager; m=ServiceManager(HarnessHttpClient("
        + repr(server)
        + ")); "
    )
    result = {
        "server": server,
        "installed_root": str(installed),
        "tasks_created": 0,
        "external_model_calls": 0,
    }
    try:
        with (output / "service-start.log").open("w") as start_log:
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    manager_code
                    + "print(m.operate('start', authorized_repo=__import__('pathlib').Path("
                    + repr(str(scratch / "repos"))
                    + ")))",
                ],
                cwd=installed,
                env=env,
                check=True,
                stdout=start_log,
                stderr=subprocess.STDOUT,
                timeout=35,
            )
        # Register with an explicit display name; run will reuse this repository identity.
        register = (
            "from app.cli.client import HarnessHttpClient; "
            "from pathlib import Path; HarnessHttpClient("
            + repr(server)
            + ").register_project(Path("
            + repr(str(repo))
            + "), name='Workbench sample')"
        )
        subprocess.run(
            [sys.executable, "-c", register],
            cwd=installed,
            env=env,
            check=True,
            capture_output=True,
            timeout=10,
        )
        # Capture the actual CLI auto-open invitation privately, then visit it with Chrome.
        # stdin is a PTY, so this exercises the interactive default, not --no-input.
        bootstrap = "import sys,webbrowser,os; from pathlib import Path; "
        bootstrap += "p=Path(" + repr(str(invitation_file)) + "); "
        bootstrap += (
            "webbrowser.open=lambda url,**kw: (p.write_text(url),p.chmod(0o600),True)[-1]; "
        )
        bootstrap += "from app.cli.main import main; sys.exit(main(['run','--yes','--detach']))"
        master, slave = pty.openpty()
        try:
            cli = subprocess.run(
                [sys.executable, "-c", bootstrap],
                cwd=repo,
                env=env,
                stdin=slave,
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            os.close(master)
            os.close(slave)
        (output / "cli.stdout").write_text(cli.stdout)
        (output / "cli.stderr").write_text(cli.stderr)
        assert cli.returncode == 0, "CLI run failed; see saved output"
        task = json.loads(cli.stdout)
        result["audit_id"] = task["audit_id"]
        result["auto_open_requested"] = invitation_file.is_file()
        assert invitation_file.is_file(), "CLI did not request automatic browser opening"
        browser_env = {
            **env,
            "WORKBENCH_URL": server,
            "WORKBENCH_INVITE_FILE": str(invitation_file),
            "WORKBENCH_AUDIT_ID": task["audit_id"],
            "WORKBENCH_OUTPUT": str(output),
        }
        with (output / "browser.log").open("w") as log:
            browser = subprocess.run(
                [str(ROOT / "frontend/node_modules/.bin/playwright"), "test"],
                cwd=ROOT / "frontend",
                env=browser_env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=180,
            )
        result["browser_exit_code"] = browser.returncode
        # Read back the existing task only; never submit a replacement after a failure.
        read_report = (
            "import json; from app.cli.client import HarnessHttpClient; "
            "print(json.dumps(HarnessHttpClient("
            + repr(server)
            + ").get_report("
            + repr(task["audit_id"])
            + ")))"
        )
        response = subprocess.run(
            [sys.executable, "-c", read_report],
            cwd=installed,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        report = json.loads(response.stdout)
        save(output / "real-report.json", report)
        with sqlite3.connect(state / "audit.db") as db:
            result["tasks_created"] = db.execute("select count(*) from audit_jobs").fetchone()[0]
        result["api_passed"] = report["api_validation"]["passed_tests"]
        result["cleanup"] = report.get("execution", {}).get("cleanup", {})
        assert result["tasks_created"] == 1
        assert report["api_validation"]["executed"] and result["api_passed"] == 1
        assert result["cleanup"].get("status") == "passed"
        assert browser.returncode == 0, "Browser checks failed; see browser.log"
        result["passed"] = True
    finally:
        invitation_file.unlink(missing_ok=True)
        with (output / "service-stop.log").open("w") as log:
            stopped = subprocess.run(
                [sys.executable, "-c", manager_code + "print(m.operate('stop'))"],
                cwd=installed,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=45,
            )
            result["service_stop_exit"] = stopped.returncode
        for log in (state / "access/services").glob("*/*.log"):
            shutil.copy2(log, output / ("service-" + log.name))
        # Save scoped instance evidence before deleting private access credentials.
        sys.path.insert(0, str(ROOT))
        import docker
        from app.core.config import Settings
        from app.execution.context import instance_id

        settings = Settings(
            _env_file=None,
            database_url=env["DATABASE_URL"],
            workspace_root=state / "jobs",
            local_access_root=state / "access",
        )
        client = docker.from_env(timeout=8)
        filters = {"label": "audit-harness.instance=" + instance_id(settings)}
        result["remaining_resources"] = {
            "containers": len(client.containers.list(all=True, filters=filters)),
            "networks": len(client.networks.list(filters=filters)),
            "volumes": len(client.volumes.list(filters=filters)),
        }
        client.close()
        # Keep database and audit evidence, but never the invitation or access token.
        if (state / "audit.db").exists():
            shutil.copy2(state / "audit.db", output / "audit.db")
        if (state / "jobs").exists():
            shutil.copytree(state / "jobs", output / "jobs", dirs_exist_ok=True)
        save(output / "verification.json", result)
        if result.get("service_stop_exit") == 0 and not any(
            result.get("remaining_resources", {}).values()
        ):
            shutil.rmtree(scratch)
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
