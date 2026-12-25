"""Audit Harness command-line entrypoint."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from app.cli.client import ApiError, CliError, HarnessHttpClient, HttpRequestError
from app.cli.formatters import (
    format_audit_submitted,
    format_json,
    format_report,
    format_status,
    format_watch_completed,
    format_watch_tick,
    is_terminal_status,
)
from app.core.exceptions import AuditHarnessError

DEFAULT_SERVER = "http://127.0.0.1:8000"


class HarnessClient(Protocol):
    """Protocol used by tests to inject a fake client."""

    def create_audit(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create an audit task."""

    def project_environment(self, project_id: str, environment=None) -> dict[str, Any]:
        """Get or update project environment defaults."""

    def cancel_audit(self, audit_id: str) -> dict[str, Any]:
        """Request cancellation; running work stops asynchronously."""

    def get_status(self, audit_id: str) -> dict[str, Any]:
        """Fetch audit status."""

    def get_report(self, audit_id: str) -> dict[str, Any]:
        """Fetch audit report."""


class CliArgumentError(CliError):
    """Raised when CLI arguments are invalid."""

    exit_code = 2


class WatchTimeoutError(CliError):
    """Raised when watch times out before audit completion."""

    exit_code = 4


def main(
    argv: Sequence[str] | None = None,
    client: HarnessClient | None = None,
) -> int:
    """Run the Audit Harness CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        selected_client = client or HarnessHttpClient(resolve_server(args))
        output = dispatch(args, selected_client)
        from app.cli.project_commands import Result

        if isinstance(output, Result):
            if isinstance(output.value, str):
                print(output.value)
            else:
                print(json.dumps(output.value, ensure_ascii=False, default=str, indent=2))
            return output.code
    except KeyboardInterrupt:
        print("已中断当前操作；已提交任务不会自动取消", file=sys.stderr)
        return 130
    except ValidationError as exc:
        print(
            "配置或套件格式错误："
            + "; ".join(".".join(map(str, e["loc"])) + ": " + e["msg"] for e in exc.errors()),
            file=sys.stderr,
        )
        return 2
    except AuditHarnessError as exc:
        print("准备失败：" + str(exc), file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print("输入或文件错误：" + str(exc), file=sys.stderr)
        return 2
    except CliArgumentError as exc:
        print(f"Error\nmsg: {exc}", file=sys.stderr)
        return exc.exit_code
    except ApiError as exc:
        print(f"Error\ncode: {exc.code}\nmsg: {exc.msg}", file=sys.stderr)
        return (
            (2 if exc.code in {10001, 20001, 20002} else 3)
            if args.command in {"init", "check", "run", "logs", "service"}
            else exc.exit_code
        )
    except HttpRequestError as exc:
        print(f"Error\nmsg: {exc}", file=sys.stderr)
        return exc.exit_code
    except CliError as exc:
        print(f"Error\nmsg: {exc}", file=sys.stderr)
        return exc.exit_code
    if output:
        print(output)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser."""
    parser = argparse.ArgumentParser(prog="audit-harness")
    subparsers = parser.add_subparsers(dest="command", required=True)
    from app.cli.project_commands import add_arguments

    for command in ("init", "check", "run", "logs", "service"):
        entry = subparsers.add_parser(command)
        _add_server_argument(entry)
        add_arguments(entry, preparation=command in {"init", "run"})
        if command == "check":
            entry.add_argument("--connect", action="store_true")
        elif command == "run":
            scope = entry.add_mutually_exclusive_group()
            scope.add_argument("--full", action="store_true", help="全量审计（默认）")
            scope.add_argument(
                "--branch", action="store_true", help="兼容入口：从配置中的比较分支共同祖先审计"
            )
            scope.add_argument(
                "--worktree", action="store_true", help="审计未提交改动，默认包含未忽略的新文件"
            )
            entry.add_argument(
                "--base",
                metavar="COMMIT",
                help="从指定提交开始审计到 HEAD，包含该提交；与 --branch 合用时保留旧分支比较方式",
            )
            entry.add_argument("--allow-dirty", action="store_true")
            untracked = entry.add_mutually_exclusive_group()
            untracked.add_argument(
                "--include-untracked", dest="include_untracked", action="store_true"
            )
            untracked.add_argument(
                "--exclude-untracked", dest="include_untracked", action="store_false"
            )
            entry.set_defaults(include_untracked=None)
            entry.add_argument("--no-browser", action="store_true", help="不自动打开任务详情页")
            entry.add_argument("--detach", action="store_true")
            entry.add_argument("--timeout", type=int, default=900)
            entry.add_argument("--llm-policy", choices=["disabled", "mock"], default="disabled")
        elif command == "logs":
            entry.add_argument("--audit-id")
            entry.add_argument("--follow", action="store_true")
            entry.add_argument("--timeout", type=int, default=900)
        elif command == "service":
            entry.add_argument("action", choices=["status", "start", "stop"])
    ui = subparsers.add_parser("ui", help="打开本地任务工作台")
    _add_server_argument(ui)
    ui.add_argument("--repo", help="首次启动时授权的项目目录")
    ui.add_argument("--audit-id")
    auth = subparsers.add_parser("auth", help="manage local access without printing secrets")
    _add_server_argument(auth)
    auth.add_argument("action", choices=("init", "rotate", "status", "browser"))
    auth.add_argument("--access-root", type=Path)
    subparsers.add_parser("worker", help="run the local durable task Worker")
    serve = subparsers.add_parser("serve", help="start loopback-only audit service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    _add_audit_parser(subparsers)
    cancel = subparsers.add_parser("cancel", help="request cancellation of an audit")
    _add_server_argument(cancel)
    cancel.add_argument("--audit-id")
    add_arguments(cancel)
    _add_status_parser(subparsers)
    _add_watch_parser(subparsers)
    _add_report_parser(subparsers)
    environment = subparsers.add_parser("environment", help="get or set project environment")
    _add_server_argument(environment)
    environment.add_argument("--project-id", required=True)
    environment.add_argument("--file", help="environment JSON; omit to show defaults")
    return parser


def _add_audit_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the audit subcommand."""
    parser = subparsers.add_parser("audit", help="submit an audit task")
    _add_server_argument(parser)
    parser.add_argument("--project-id")
    parser.add_argument("--environment-file")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--mode", choices=("full", "change"), default="full")
    parser.add_argument("--api-doc-file", required=True)
    parser.add_argument("--patch-file")
    parser.add_argument("--base-commit")
    parser.add_argument("--llm-policy", choices=("mock", "disabled"), default="mock")
    parser.add_argument("--requester-id", default="cli")
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--json", action="store_true")


def _add_status_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the status subcommand."""
    parser = subparsers.add_parser("status", help="show audit task status")
    _add_server_argument(parser)
    parser.add_argument("--audit-id")
    from app.cli.project_commands import add_arguments

    add_arguments(parser)


def _add_watch_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the watch subcommand."""
    parser = subparsers.add_parser("watch", help="poll audit task until completion")
    _add_server_argument(parser)
    parser.add_argument("--audit-id", required=True)
    parser.add_argument("--interval", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--json", action="store_true")


def _add_report_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the report subcommand."""
    parser = subparsers.add_parser("report", help="show audit report summary")
    _add_server_argument(parser)
    parser.add_argument("--audit-id")
    from app.cli.project_commands import add_arguments

    add_arguments(parser)
    parser.add_argument("--full", dest="full_report", action="store_true")
    parser.add_argument("--output")
    parser.add_argument("--path-only", action="store_true")


def _add_server_argument(parser: argparse.ArgumentParser) -> None:
    """Add the shared server option to one subcommand."""
    parser.add_argument(
        "--server",
        default=None,
        help="Harness HTTP server, default uses AUDIT_HARNESS_SERVER or localhost",
    )


def resolve_server(args: argparse.Namespace) -> str:
    """Resolve server from CLI argument, environment, or default."""
    from app.core.config import get_settings

    settings = get_settings()
    host = f"[{settings.local_host}]" if ":" in settings.local_host else settings.local_host
    return (
        getattr(args, "server", None)
        or os.getenv("AUDIT_HARNESS_SERVER")
        or f"http://{host}:{settings.local_port}"
    )


def dispatch(args: argparse.Namespace, client: HarnessClient) -> str:
    """Dispatch one parsed command."""
    if (
        args.command in {"init", "check", "run", "logs", "service"}
        or (args.command in {"status", "report", "cancel"} and not args.audit_id)
        or (args.command == "report" and (args.full_report or args.output))
    ):
        from app.cli.project_commands import execute

        return execute(args, client)
    if args.command == "ui":
        from app.cli.browser import open_workbench
        from app.cli.service_manager import ServiceManager
        from app.projects.onboarding import discover

        ServiceManager(client).operate(
            "start", authorized_repo=discover(args.repo) if args.repo else None
        )
        if args.audit_id:
            client.get_status(args.audit_id)
        from app.cli.project_commands import Result

        return Result(open_workbench(client, args.audit_id))
    if args.command == "worker":
        from app.worker import main as worker_main

        worker_main([])
        return ""
    if args.command == "serve":
        from app.server import main as serve

        serve(["--host", args.host, "--port", str(args.port)])
        return ""
    if args.command == "auth":
        from app.core.config import get_settings
        from app.security.access import LocalAccess

        access = LocalAccess(args.access_root or get_settings().local_access_root)
        try:
            if args.action in {"init", "rotate"}:
                access.initialize(rotate=args.action == "rotate")
                return "Local credential is ready; location: " + str(access.root)
            if args.action == "status":
                access.token()
                return "Local credential is available"
            if args.action == "browser":
                import webbrowser

                browser_client = HarnessHttpClient(resolve_server(args), access_root=access.root)
                data = browser_client._request("POST", "/api/v1/local/bootstrap")
                webbrowser.open(browser_client.server + "/local/connect#" + data["bootstrap_token"])
                return "Opened a short-lived local browser invitation"
        except (OSError, ValueError, KeyError) as exc:
            raise CliArgumentError(
                "local credential operation failed; check private directory and initialization"
            ) from exc
    if args.command == "environment":
        try:
            environment = json.loads(Path(args.file).read_text()) if args.file else None
        except (ValueError, OSError) as exc:
            raise CliArgumentError("cannot read environment JSON file") from exc
        return format_json(client.project_environment(args.project_id, environment))
    if args.command == "audit":
        return run_audit(args, client)
    if args.command == "cancel":
        return format_json(client.cancel_audit(args.audit_id))
    if args.command == "status":
        data = client.get_status(args.audit_id)
        return format_json(data) if args.json else format_status(data)
    if args.command == "watch":
        data = run_watch(args, client)
        return format_json(data) if args.json else format_watch_completed(data)
    if args.command == "report":
        data = client.get_report(args.audit_id)
        return format_json(data) if args.json else format_report(data, args.path_only)
    raise CliArgumentError(f"unknown command: {args.command}")


def run_audit(args: argparse.Namespace, client: HarnessClient) -> str:
    """Submit an audit task and optionally wait for completion."""
    payload = build_audit_payload(args)
    data = client.create_audit(payload)
    if args.wait:
        audit_id = data.get("audit_id")
        if not audit_id:
            raise CliArgumentError("audit response missing audit_id")
        completed = wait_for_audit(
            client,
            str(audit_id),
            interval=3,
            timeout=args.timeout,
            emit_ticks=False,
        )
        return format_json(completed) if args.json else format_watch_completed(completed)
    return format_json(data) if args.json else format_audit_submitted(data)


def run_watch(args: argparse.Namespace, client: HarnessClient) -> dict[str, Any]:
    """Poll audit status until a terminal status is reached."""
    return wait_for_audit(
        client,
        args.audit_id,
        interval=args.interval,
        timeout=args.timeout,
        emit_ticks=not args.json,
    )


def wait_for_audit(
    client: HarnessClient,
    audit_id: str,
    interval: int,
    timeout: int,
    emit_ticks: bool,
) -> dict[str, Any]:
    """Poll the Harness service until the audit finishes or times out."""
    start = time.monotonic()
    last_line = ""
    while True:
        elapsed = int(time.monotonic() - start)
        if elapsed > timeout:
            raise WatchTimeoutError(f"watch timed out after {timeout}s")
        data = client.get_status(audit_id)
        status = str(data.get("status", ""))
        line = format_watch_tick(data, elapsed)
        if emit_ticks and line != last_line:
            print(line)
            last_line = line
        if is_terminal_status(status):
            return data
        time.sleep(max(1, interval))


def build_audit_payload(args: argparse.Namespace) -> dict[str, Any]:
    """Build the POST /audits request body from CLI arguments."""
    repo = Path(args.repo).expanduser()
    if not repo.exists():
        raise CliArgumentError(f"repo path does not exist: {repo}")
    api_doc_file = Path(args.api_doc_file).expanduser()
    if not api_doc_file.exists():
        raise CliArgumentError(f"api doc file does not exist: {api_doc_file}")
    payload: dict[str, Any] = {
        "requester_id": args.requester_id,
        "repo": str(repo),
        "audit_mode": args.mode,
        "llm_policy": args.llm_policy,
        "api_document_markdown": api_doc_file.read_text(encoding="utf-8"),
    }
    if getattr(args, "project_id", None):
        payload["project_id"] = args.project_id
    if getattr(args, "environment_file", None):
        try:
            payload["environment"] = json.loads(Path(args.environment_file).read_text())
        except (ValueError, OSError) as exc:
            raise CliArgumentError("cannot read environment JSON file") from exc
    if args.llm_policy == "mock":
        payload["llm_mock_profile"] = "generic-agent"
    if args.mode == "change":
        if not args.base_commit:
            raise CliArgumentError("change mode requires --base-commit")
        if not args.patch_file:
            raise CliArgumentError("change mode requires --patch-file")
        patch_file = Path(args.patch_file).expanduser()
        if not patch_file.exists():
            raise CliArgumentError(f"patch file does not exist: {patch_file}")
        payload["base_commit"] = args.base_commit
        payload["patch"] = patch_file.read_text(encoding="utf-8")
    elif args.patch_file or args.base_commit:
        raise CliArgumentError("full mode does not accept --patch-file or --base-commit")
    return payload


if __name__ == "__main__":
    raise SystemExit(main())
