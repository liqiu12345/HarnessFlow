"""Manage only local processes created by this CLI, with verified PID identities."""

import fcntl
import hashlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.cli.client import HarnessHttpClient, HttpRequestError
from app.core.config import PROJECT_ROOT, get_settings
from app.projects.onboarding import digest
from app.security.files import private_directory, read_private, write_private


def identity(pid):
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart=", "-o", "command="], capture_output=True, text=True
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def source_fingerprint():
    """Fingerprint the installed Python application, including uncommitted edits."""
    checksum = hashlib.sha256()
    try:
        for path in sorted((PROJECT_ROOT / "app").rglob("*.py")):
            checksum.update(str(path.relative_to(PROJECT_ROOT)).encode())
            checksum.update(b"\0")
            checksum.update(hashlib.sha256(path.read_bytes()).digest())
    except OSError:
        return None
    return checksum.hexdigest()


class ServiceManager:
    def __init__(self, client):
        self.client = client
        self.settings = get_settings()
        self.root = self.settings.local_access_root / "services" / digest(client.server)[:16]

    def _read(self):
        path = self.root / "managed.json"
        return json.loads(read_private(path)) if path.is_file() else {"processes": {}}

    def _alive(self, row):
        return bool(row.get("identity")) and identity(row["pid"]) == row["identity"]

    def reachable(self):
        status = self.client._request("GET", "/api/v1/projects/local/status")
        if status.get("project_cli_protocol") != 1:
            raise HttpRequestError("服务版本不支持项目 CLI，请先升级并重启实例")
        return status

    def _occupied(self):
        parsed = urlsplit(self.client.server)
        try:
            with socket.create_connection((parsed.hostname, parsed.port or 80), timeout=0.4):
                return True
        except OSError:
            return False

    def _stop(self, data, *, order=("worker", "api")):
        for name in order:
            row = data["processes"].get(name, {})
            if self._alive(row):
                os.kill(row["pid"], signal.SIGTERM)
                end = time.monotonic() + min(35, self.settings.worker_cleanup_seconds + 5)
                while self._alive(row) and time.monotonic() < end:
                    time.sleep(0.1)
                if self._alive(row):
                    raise HttpRequestError("受管理进程尚未完成停止；请检查日志，不强制杀死未知进程")

    def _idle(self):
        prefix = "sqlite+aiosqlite:///"
        url = self.settings.database_url
        if not url.startswith(prefix) or "?" in url:
            return False
        path = Path(url.removeprefix(prefix))
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        try:
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as db:
                return (
                    db.execute(
                        "SELECT 1 FROM audit_jobs WHERE status NOT IN "
                        "('passed','failed','error','cancelled') LIMIT 1"
                    ).fetchone()
                    is None
                )
        except sqlite3.Error:
            return False

    def operate(self, action, authorized_repo=None, *, refresh=False):
        private_directory(self.root)
        fd = os.open(self.root / "manager.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self._read()
            if action == "status":
                return {
                    "server": self.client.server,
                    "managed": {key: self._alive(row) for key, row in data["processes"].items()},
                    "log_directory": str(self.root),
                }
            if action == "stop":
                self._stop(data)
                write_private(self.root / "managed.json", {"processes": {}})
                return {"server": self.client.server, "stopped": True}
            available = None
            try:
                available = self.reachable()
            except HttpRequestError:
                if self._occupied():
                    raise HttpRequestError(
                        "地址已被占用、服务过旧或凭证不匹配；不会停止已有服务"
                    ) from None
            fingerprint = source_fingerprint() if refresh or not available else None
            restarted = False
            if available and available.get("worker_active"):
                owned = all(
                    self._alive(data["processes"].get(name, {})) for name in ("api", "worker")
                )
                changed = fingerprint is not None and fingerprint != data.get("source_fingerprint")
                if not (owned and changed and self._idle()):
                    return {"server": self.client.server, "reused": True, "worker_active": True}
                self._stop(data, order=("api", "worker"))
                data["processes"] = {}
                available = None
                restarted = True
            if not available and fingerprint is None:
                fingerprint = source_fingerprint()
            if available and not self._alive(data["processes"].get("api", {})):
                raise HttpRequestError(
                    "已有 API 的 Worker 未运行；请启动原实例 Worker，不自动接管其他实例"
                )
            allowed_root = (
                self.settings.audit_repo_root or data.get("authorized_root") or authorized_repo
            )
            if not allowed_root:
                raise HttpRequestError("请通过 --repo 指定授权项目，或配置 AUDIT_REPO_ROOT")
            environment = {**os.environ, "AUDIT_REPO_ROOT": str(allowed_root)}
            self.settings.workspace_root.parent.mkdir(parents=True, exist_ok=True)
            data["authorized_root"] = str(allowed_root)
            parsed = urlsplit(self.client.server)
            if (
                parsed.scheme != "http"
                or parsed.hostname != self.settings.local_host
                or (parsed.port or 80) != self.settings.local_port
            ):
                raise HttpRequestError(
                    "显式服务地址不可用；只自动启动本实例配置的 LOCAL_HOST/LOCAL_PORT"
                )
            from app.security.access import LocalAccess

            LocalAccess(self.settings.local_access_root).initialize()
            started = []
            try:
                processes = (
                    (
                        "api",
                        [
                            "-m",
                            "app.server",
                            "--host",
                            self.settings.local_host,
                            "--port",
                            str(self.settings.local_port),
                        ],
                    ),
                    ("worker", ["-m", "app.worker"]),
                )
                for name, arguments in processes:
                    if available and name == "api":
                        continue
                    with (self.root / f"{name}.log").open("ab") as log:
                        process = subprocess.Popen(
                            [sys.executable, *arguments],
                            cwd=PROJECT_ROOT,
                            stdin=subprocess.DEVNULL,
                            stdout=log,
                            stderr=log,
                            start_new_session=True,
                            env=environment,
                        )
                    started.append(process)
                    data["processes"][name] = {
                        "pid": process.pid,
                        "identity": identity(process.pid),
                    }
                    write_private(self.root / "managed.json", data)
                    if name == "api":
                        end = time.monotonic() + 20
                        while time.monotonic() < end:
                            if process.poll() is not None:
                                raise HttpRequestError(
                                    "本地 API 启动失败；查看 " + str(self.root / "api.log")
                                )
                            try:
                                self.reachable()
                                break
                            except HttpRequestError:
                                time.sleep(0.2)
                        else:
                            raise HttpRequestError("本地 API 启动超时")
                    else:
                        end = time.monotonic() + 15
                        while time.monotonic() < end:
                            if process.poll() is not None:
                                raise HttpRequestError(
                                    "Worker 未启动，请检查现有 Worker、数据库升级和 worker.log"
                                )
                            if self.reachable().get("worker_active"):
                                break
                            time.sleep(0.2)
                        else:
                            raise HttpRequestError("Worker 未完成启动，请检查 worker.log")
                    data["processes"][name]["identity"] = identity(process.pid)
                    write_private(self.root / "managed.json", data)
                if fingerprint is not None:
                    data["source_fingerprint"] = fingerprint
                    write_private(self.root / "managed.json", data)
                return {
                    "server": self.client.server,
                    "started": True,
                    "restarted": restarted,
                    "logs": str(self.root),
                    "authorized_root": str(allowed_root),
                }
            except BaseException:
                for process in reversed(started):
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            pass
                raise
        finally:
            os.close(fd)


def ensure_client(client, args):
    if not isinstance(client, HarnessHttpClient):
        return
    if args.server or os.getenv("AUDIT_HARNESS_SERVER"):
        # An explicitly selected endpoint is never implicitly managed.
        ServiceManager(client).reachable()
    else:
        ServiceManager(client).operate(
            "start",
            refresh=args.command == "run",
            authorized_repo=__import__("app.projects.onboarding", fromlist=["discover"]).discover(
                args.repo
            ),
        )
