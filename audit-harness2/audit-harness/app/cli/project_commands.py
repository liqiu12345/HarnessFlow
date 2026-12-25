"""Project-first terminal workflow. Decisions are deterministic; models propose data only."""

import getpass
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from app.api_testing.suite_validator import validate_suite
from app.cli.client import CliError
from app.projects.onboarding import (
    CONFIG,
    SUITE,
    atomic_json,
    atomic_text,
    digest,
    discover,
    load_config,
    read_text,
    tool_checks,
)
from app.projects.snapshot import plan
from app.schemas.audit import ProjectConfigInput
from app.schemas.environment import EnvironmentInput


class InputError(CliError):
    exit_code = 2


@dataclass
class Result:
    value: object
    code: int = 0


class Questions:
    def __init__(self, args):
        self.enabled = sys.stdin.isatty() and not args.no_input and not args.json
        self.yes = args.yes

    def choose(self, message, choices, default=None):
        if not self.enabled:
            raise InputError(message + "；请使用明确参数，非交互模式不会猜测")
        print(message, file=sys.stderr)
        for i, label in enumerate(choices, 1):
            print(f"  {i}. {label}", file=sys.stderr)
        while True:
            answer = input(f"请选择{f' [{default + 1}]' if default is not None else ''}：").strip()
            if not answer and default is not None:
                return default
            if answer.isdigit() and 1 <= int(answer) <= len(choices):
                return int(answer) - 1
            print("请输入选项编号", file=sys.stderr)

    def text(self, message, default=None):
        if not self.enabled:
            raise InputError(message + "；请通过参数或 project.json 补充")
        answer = input(message + (f" [{default}]" if default else "") + "：").strip()
        return answer or default

    def confirm(self, message):
        if self.yes:
            return
        if self.choose(message, ["确认", "取消"], 1) != 0:
            raise InputError("已取消，原配置和套件未被覆盖")


def add_arguments(parser, *, preparation=False):
    parser.add_argument("--repo", help="项目路径；默认从当前目录识别仓库")
    parser.add_argument("--config", default=CONFIG, help="仓库内接入配置")
    parser.add_argument("--no-input", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--json", action="store_true")
    if preparation:
        analysis = parser.add_mutually_exclusive_group()
        analysis.add_argument(
            "--analyze-project", action="store_true", help="重新让模型整理项目运行配置"
        )
        analysis.add_argument(
            "--manual-config", action="store_true", help="跳过模型项目分析，手动填写配置"
        )
        parser.add_argument("--document", help="仓库内接口 Markdown")
        parser.add_argument("--suite", help="仓库内已有验收套件")
        parser.add_argument("--generate-suite", action="store_true")
        parser.add_argument(
            "--skip-analysis", action="store_true", help="复用已有套件，不运行可选 AI 分析"
        )
        parser.add_argument(
            "--apply-suggestions", action="store_true", help="明确应用校验通过的补测提案"
        )
        parser.add_argument(
            "--generate-from-project", action="store_true", help="从项目材料整理初始接口测试建议"
        )
        parser.add_argument("--regenerate", action="store_true", help="明确重新生成验收套件")
        parser.add_argument("--generate-compose", action="store_true")
        parser.add_argument("--compose-document", help="生成 Compose 的环境说明")
        parser.add_argument("--environment-file", help="仓库内完整环境 JSON")
        parser.add_argument("--environment", choices=["legacy", "existing", "compose"])
        parser.add_argument(
            "--change-environment",
            action="store_true",
            help="重新选择临时环境或已有测试环境，保留验收套件",
        )
        parser.add_argument("--base-url")
        parser.add_argument(
            "--auth-env",
            action="append",
            default=[],
            metavar="HEADER=ENV",
            help="从本 CLI 环境变量导入完整认证请求头值，保存为目标绑定的本机私有引用",
        )
        parser.add_argument(
            "--auth-ref", action="append", default=[], metavar="HEADER=REF", help="复用本机凭证引用"
        )
        parser.add_argument("--clear-auth", action="store_true", help="清除当前环境的认证引用")
        parser.add_argument("--change-auth", action="store_true", help="重新选择已有环境的认证方式")
        parser.add_argument("--openapi-path", help="明确同意准备阶段读取已有服务的此 OpenAPI 路径")
        parser.add_argument("--readiness-path", help="已有服务的就绪路径，默认 /health")
        parser.add_argument("--compose-file")
        parser.add_argument("--target-service")
        parser.add_argument("--startup-command")
        parser.add_argument("--port", type=int)
        parser.add_argument("--runtime", choices=["3.10", "3.11", "3.12"])


def _environment_label(environment):
    if environment.get("mode") == "existing":
        return "已有测试环境 " + str(environment.get("base_url", ""))
    return "Compose 临时环境" if environment.get("provider") == "compose" else "单应用临时环境"


def _select_environment(args, questions, current, defaults):
    """Choose connection ownership before asking a model for startup instructions."""
    explicit = any(
        (
            args.environment,
            args.environment_file,
            args.base_url,
            args.compose_file,
            args.generate_compose,
            args.startup_command,
        )
    )
    if explicit:
        return
    environment = (
        current.environment.model_dump(mode="json") if current and current.environment else defaults
    ) or {}
    if environment and not args.change_environment:
        print(
            "复用运行环境："
            + _environment_label(environment)
            + "；需要切换时使用 --change-environment。",
            file=sys.stderr,
        )
        return
    if not questions.enabled:
        if args.change_environment:
            raise InputError(
                "非交互切换环境请使用 --environment existing --base-url 地址，或明确的临时环境配置"
            )
        return
    choice = questions.choose(
        "本次使用哪种运行环境？",
        ["临时环境（工具负责启动和清理）", "已有测试环境（请先自行启动服务）", "取消"],
        1 if environment.get("mode") == "existing" else 0,
    )
    if choice == 2:
        raise InputError("已取消，原配置和验收文件未修改")
    if choice == 1:
        args.environment = "existing"
        previous = environment if environment.get("mode") == "existing" else {}
        args.base_url = questions.text("已启动的测试服务地址", previous.get("base_url"))
        if not args.base_url:
            raise InputError("测试服务地址不能为空，请填写已启动服务的 HTTP(S) 地址")
        args.readiness_path = args.readiness_path or questions.text(
            "服务就绪路径", (previous.get("readiness") or {}).get("path", "/health")
        )
        print(
            "将直接连接已有服务；请提前启动，工具不会替你启动、重启或停止该服务。", file=sys.stderr
        )
    else:
        args._environment_choice = "temporary"
        if environment.get("mode") == "existing":
            args._replace_environment = True
            args.analyze_project = True


def _configure_auth(args, questions, value, client):
    """Keep secret values out of API payloads, project files and terminal output."""
    env = value.get("environment") or {}
    supplied = bool(getattr(args, "auth_env", []) or getattr(args, "auth_ref", []))
    if env.get("mode") != "existing":
        if supplied:
            raise InputError("临时环境不处理通用登录凭证；请使用项目原生测试模式或选择已有测试环境")
        return
    from app.core.config import get_settings
    from app.security.credentials import store

    root = getattr(client, "access_root", None) or get_settings().local_access_root
    if getattr(args, "clear_auth", False):
        env["auth_refs"] = {}
        env["auth_mode"] = "none"
    refs = dict(env.get("auth_refs") or {})
    for entry in getattr(args, "auth_env", []):
        header, sep, name = entry.partition("=")
        secret = os.environ.get(name) if sep else None
        if not secret:
            raise InputError(
                "认证环境变量未设置；格式为 --auth-env HEADER=ENV（变量内容为完整请求头值）"
            )
        refs[header] = store(root, env["base_url"], header, secret)
    for entry in getattr(args, "auth_ref", []):
        header, sep, ref = entry.partition("=")
        if not sep or not ref.startswith("local:"):
            raise InputError("请使用 --auth-ref HEADER=local:引用编号")
        from app.security.credentials import resolve

        resolve(root, ref, env["base_url"], header)
        refs[header] = ref
    if (
        not supplied
        and (
            not refs
            and env.get("auth_mode") is None
            and not getattr(args, "_reuse_auth", False)
            or getattr(args, "change_auth", False)
        )
        and not getattr(args, "clear_auth", False)
        and getattr(questions, "enabled", False)
    ):
        choice = questions.choose(
            "已有服务如何认证？",
            ["不需要认证", "Bearer Token", "自定义请求头（如 X-API-Key）", "Cookie"],
            0,
        )
        refs = {}
        env["auth_mode"] = "none"
        if choice:
            header = {1: "Authorization", 2: "X-API-Key", 3: "Cookie"}[choice]
            if choice == 2:
                header = questions.text("自定义请求头名称", header)
            secret = getpass.getpass("测试凭证（输入不回显，仅保存在本机）：").strip()
            if choice == 1 and not secret.lower().startswith("bearer "):
                secret = "Bearer " + secret
            refs[header] = store(root, env["base_url"], header, secret)
    env["auth_refs"] = refs
    env["auth_mode"] = "headers" if refs else "none"


def setup_config(repo, args, questions, project_default=None, proposal=None):
    current = load_config(repo, args.config)
    value = current.model_dump(mode="json", exclude_none=True) if current else {"version": 1}
    if getattr(args, "_replace_environment", False):
        for name in ("environment", "startup", "setup_commands"):
            value.pop(name, None)
    if proposal:
        value.update(proposal)
    if not value.get("environment") and project_default:
        value["environment"] = project_default
    if args.runtime:
        value["runtime"] = {"language": "python", "version": args.runtime}
    if not current and not value.get("dependency") and (repo / "requirements.txt").is_file():
        value["dependency"] = {"type": "python", "manifest": "requirements.txt"}
    if args.environment_file:
        value["environment"] = EnvironmentInput.model_validate_json(
            read_text(repo, args.environment_file)
        ).model_dump(mode="json")
    elif args.environment or args.base_url or args.compose_file:
        mode = args.environment or ("existing" if args.base_url else "compose")
        if mode == "existing":
            address = args.base_url or questions.text("已启动的测试服务地址")
            previous = value.get("environment") or {}
            same_target = previous.get("mode") == "existing" and str(
                previous.get("base_url", "")
            ).rstrip("/") == str(address).rstrip("/")
            environment = dict(previous) if same_target else {"mode": "existing"}
            readiness = dict(environment.get("readiness") or {})
            readiness["path"] = args.readiness_path or readiness.get("path") or "/health"
            environment.update(mode="existing", base_url=address, readiness=readiness)
            value["environment"] = environment
        elif mode == "compose":
            value["environment"] = {
                "mode": "temporary",
                "provider": "compose",
                "readiness": {"path": args.readiness_path or "/health"},
                "compose": {
                    "file": args.compose_file or questions.text("Compose 文件相对路径"),
                    "target_service": args.target_service or questions.text("目标服务名称"),
                    "port": args.port or int(questions.text("目标服务端口")),
                },
            }
        else:
            value["environment"] = {"mode": "temporary", "provider": "legacy"}
    elif not value.get("environment") and not args.generate_compose:
        value["environment"] = {"mode": "temporary", "provider": "legacy"}
    managed = (
        value.get("environment", {}).get("provider", "legacy") == "legacy"
        and value.get("environment", {}).get("mode", "temporary") == "temporary"
    )
    if managed and not args.generate_compose:
        startup = dict(value.get("startup") or {})
        command = args.startup_command or startup.get("command")
        if not command:
            command = questions.text("启动命令（从仓库根目录执行）")
        value["startup"] = {"command": command, "port": args.port or startup.get("port") or 8000}
    elif not managed:
        value.pop("startup", None)
        value.pop("setup_commands", None)
    acceptance = dict(value.get("acceptance") or {})
    if args.suite:
        acceptance["suite"] = args.suite
    if args.document:
        acceptance["document"] = args.document
    value["acceptance"] = {
        "suite": acceptance.get("suite", SUITE),
        **({"document": acceptance["document"]} if acceptance.get("document") else {}),
    }
    return value, current


def _project_proposal(repo, args, questions, client, project_id, defaults):
    current = (
        None if getattr(args, "_replace_environment", False) else load_config(repo, args.config)
    )
    if args.environment == "existing" or args.base_url or args.environment_file:
        return None
    # Confirmed config and explicitly supplied onboarding parameters do not call the model.
    explicit = any(
        (
            args.startup_command,
            args.environment,
            args.environment_file,
            args.base_url,
            args.compose_file,
            args.generate_compose,
        )
    )
    if args.manual_config or (not args.analyze_project and (current or defaults or explicit)):
        return None
    if not questions.enabled and not args.yes:
        raise InputError("运行配置需要确认；使用 --yes，或 --manual-config 并提供明确配置")
    print("正在调用模型分析项目说明、配置和后端入口；不会执行项目代码。", file=sys.stderr)
    response = client.prepare_project(
        project_id, {"kind": "project", "regenerate": args.analyze_project}
    )
    config = response["config"]
    print("\n已整理出项目运行方式：", file=sys.stderr)
    print("审计对象：Python 后端（不含前端页面验收）", file=sys.stderr)
    print("后端目录：" + response["backend_directory"], file=sys.stderr)
    environment = config.get("environment") or {}
    if environment.get("provider") == "compose":
        compose = environment.get("compose") or {}
        print(
            "运行方式：通过 Compose 临时启动，文件 "
            + str(compose.get("file"))
            + "，目标服务 "
            + str(compose.get("target_service")),
            file=sys.stderr,
        )
    else:
        print("运行方式：由工具临时启动后端服务", file=sys.stderr)
    startup = config.get("startup") or {}
    if startup:
        print("启动命令（从项目根目录执行）：" + startup["command"], file=sys.stderr)
        print("服务端口：" + str(startup["port"]), file=sys.stderr)
    if config.get("dependency"):
        print("依赖文件：" + config["dependency"]["manifest"], file=sys.stderr)
    for command in config.get("setup_commands", []):
        print("准备命令：" + command, file=sys.stderr)
    for check in config.get("checks") or []:
        print("项目检查：" + check["name"] + " — " + check["command"], file=sys.stderr)
    print("依据文件：" + "、".join(response["evidence"]), file=sys.stderr)
    notes = [
        line.strip().lstrip("-• ").strip()
        for line in response["explanation"].splitlines()
        if re.search(r"[\u4e00-\u9fff]", line)
    ][:3]
    if len(notes) < 2:
        notes.extend((
            "以上配置由项目材料推断，实际启动和检查结果以审计执行为准。",
            "如需调整运行配置，可选择「自己填写」。",
        )[:2 - len(notes)])
    print("说明", file=sys.stderr)
    for note in notes:
        print(f"  - {note[:60]}{'…' if len(note) > 60 else ''}", file=sys.stderr)
    for item in response["missing"]:
        print("需要你核对：" + item, file=sys.stderr)
    if response["missing"] and (not questions.enabled or args.yes):
        raise InputError(
            "这些运行信息需要确认："
            + "; ".join(response["missing"])
            + "；请通过交互核对、补充项目说明，或 --manual-config 自己填写；未保存配置"
        )
    if not args.yes:
        choice = questions.choose(
            "是否使用以上运行配置？",
            ["已了解提示，继续使用" if response["missing"] else "使用以上配置", "自己填写", "取消"],
            2 if response["missing"] else 0,
        )
        if choice == 1:
            return None
        if choice == 2:
            raise InputError("已取消，原配置未被覆盖")
    return response["config"]


def selected_scope(args, questions):
    if args.command != "run":
        return "full"
    if args.full:
        return "full"
    if args.branch:
        return "branch"
    if args.worktree:
        return "worktree"
    if args.base:
        return "commit"
    return "full"


def _source(repo, scope, args, questions, config):
    from app.projects.onboarding import git

    include = getattr(args, "include_untracked", None)
    if scope == "worktree" and include is None:
        include = True
    unknown = [
        n
        for n in git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
        if ".audit-harness" not in Path(n).parts
    ]
    if scope not in {"branch", "commit"} and unknown and include is None:
        print("未跟踪文件：" + ", ".join(unknown[:20]), file=sys.stderr)
        include = questions.choose("这些新文件是否纳入本次审计", ["纳入", "排除"], 0) == 0
    branch = getattr(args, "base", None) or config.get("comparison_branch")
    if scope == "branch" and not branch:
        branch = questions.text("比较的本地分支")
    manifest, _ = plan(
        repo,
        scope=scope,
        branch=branch,
        commit=args.base if scope == "commit" else None,
        include_untracked=bool(include),
        allow_dirty=getattr(args, "allow_dirty", False),
        config_path=args.config,
        config=config,
    )
    return manifest, bool(include), branch


def _validate_config(repo, value):
    config = ProjectConfigInput.model_validate(value)
    env = config.environment
    if env is None:
        raise InputError("运行环境未确定")
    if env.mode == "temporary" and env.provider == "legacy":
        if not config.startup:
            raise InputError("请补充后端启动方式，可运行 init 由模型分析或自行填写")
        from app.runners.command_policy import CommandPolicy

        policy = CommandPolicy()
        policy.validate(config.startup.command)
        for command in config.setup_commands:
            policy.validate(command)
    if env.compose and env.compose.file:
        import yaml

        content = yaml.safe_load(read_text(repo, env.compose.file))
        if not isinstance(content, dict) or env.compose.target_service not in content.get(
            "services", {}
        ):
            raise InputError("Compose 不存在指定的目标服务")
    if config.dependency:
        read_text(repo, config.dependency.manifest)
    return config


def _local_check(repo, config_path):
    """Shared read-only preparation check for check and run."""
    config = load_config(repo, config_path)
    if config is None:
        raise InputError("项目尚未准备；可直接运行 audit-harness run，按引导完成配置")
    _validate_config(repo, config.model_dump(mode="json", exclude_none=True))
    reference = config.acceptance.suite if config.acceptance else SUITE
    suite = validate_suite(json.loads(read_text(repo, reference)))
    return config, _check_summary(repo, config_path, config, suite)


def _check_summary(repo, config_path, config, suite):
    """Describe already validated inputs without parsing or preparing them again."""
    return {
        "project": str(repo),
        "config": config_path,
        "tests": len(suite.tests),
        "tools": tool_checks(),
        "required_tools": ["git", "docker"] if config.environment.mode == "temporary" else ["git"],
        "environment_started": False,
        "connection": "未检查；使用 --connect 检查已有环境",
    }


def _connection_check(client, project_id, config_path, confirmed_target=None):
    payload = {"config_path": config_path}
    if confirmed_target:
        payload["confirmed_target"] = confirmed_target
    return client._request("POST", f"/api/v1/projects/{project_id}/check", payload)


def _target_consent(environment, suite=None):
    print(
        "本次访问授权：" + environment.base_url + "（仅限本次任务及此地址的路径范围）",
        file=sys.stderr,
    )
    print("工具不会启动或停止已有服务；不会跟随跳转访问其他地址。", file=sys.stderr)
    if suite is not None:
        writes = sum(test.method != "GET" for test in suite.tests)
        print(
            f"使用已确认套件：{len(suite.tests)} 项，其中 {writes} 项为非 GET 请求。",
            file=sys.stderr,
        )


def _check_failure(value):
    missing = [name for name in value["required_tools"] if not value["tools"].get(name)]
    if missing:
        return "未找到必要工具：" + "、".join(missing)
    connection = value["connection"]
    if isinstance(connection, dict) and connection.get("status") != "passed":
        return "已有测试服务未就绪：" + (
            connection.get("reason")
            or f"HTTP {connection.get('status_code', '未知')}，未满足就绪条件"
        )
    return None


def _candidate_suite(repo, args, questions, value, client, project_id, scope, branch):
    reference = value["acceptance"]
    path = repo / reference["suite"]
    supplied = None
    if path.exists() and not args.regenerate and not args.generate_from_project:
        supplied = validate_suite(json.loads(read_text(repo, reference["suite"])))
        if getattr(args, "skip_analysis", False) or (
            args.command == "init" and not getattr(args, "apply_suggestions", False)
        ):
            return supplied, None, None
        response = _print_suite_review(
            client, project_id, args, scope, branch, len(supplied.tests), value.get("environment")
        )
        if not response or response.get("metadata", {}).get("protocol") != "analysis-tools-v2":
            return supplied, None, None
        proposed = response.get("proposed_suite")
        env = value.get("environment") or {}
        if proposed and (env.get("data") or {}).get("access") == "read_only":
            if any(t.get("method") != "GET" for t in proposed.get("tests", [])):
                proposed = None
        apply = bool(getattr(args, "apply_suggestions", False))
        if proposed:
            print("可执行补测提案：原断言保留；新增或补强：", file=sys.stderr)
            for test in proposed.get("tests", []):
                old = next((t for t in supplied.tests if t.id == test["id"]), None)
                if old is None or old.model_dump(mode="json") != test:
                    print(json.dumps(test, ensure_ascii=False, indent=2), file=sys.stderr)
            if not apply and getattr(questions, "enabled", False):
                apply = questions.choose("如何处理补测提案？", ["保留原套件", "应用提案"], 0) == 1
        else:
            if response.get("suggestions"):
                print(
                    f"以上 {len(response['suggestions'])} 条是本次发现的测试覆盖缺口，"
                    f"未加入验收套件。本次仍执行已确认的 {len(supplied.tests)} 项测试。",
                    file=sys.stderr,
                )
            if apply:
                raise InputError("没有通过校验的可执行补测提案，未修改原套件")
        selected = validate_suite(proposed) if apply and proposed else supplied
        analysis = {k: v for k, v in response.items() if k != "proposed_suite"}
        analysis["applied"] = bool(apply and proposed)
        return (
            selected,
            {
                **response["metadata"],
                "source": "project_suite",
                "suite_digest": digest(selected.model_dump(mode="json")),
                "analysis": analysis,
            },
            None,
        )
    document = reference.get("document")
    from_project = args.generate_from_project
    if not args.generate_suite and not args.regenerate and not from_project and not document:
        choice = questions.choose(
            "如何准备本次接口验收？",
            ["让 AI 从项目中整理测试建议（推荐）", "使用已有验收材料", "取消"],
            0,
        )
        if choice == 2:
            raise InputError("已取消，项目文件未修改")
        if choice == 1:
            material = questions.text("材料路径（JSON 验收文件或 Markdown 接口说明，文件名不限）")
            if Path(material).suffix.lower() == ".json":
                suite = validate_suite(json.loads(read_text(repo, material)))
                reference["suite"] = material
                return suite, None, None
            document = material
        from_project = choice == 0
    elif not from_project and not document:
        from_project = True
    if not from_project:
        reference["document"] = document
    openapi_path = getattr(args, "openapi_path", None)
    env = value.get("environment") or {}
    if from_project and not openapi_path and env.get("mode") == "existing" and questions.enabled:
        if (
            questions.choose(
                "本次从哪里获取接口信息？",
                ["自动检查测试服务的 OpenAPI 契约", "使用项目材料"],
                1,
            )
            == 0
        ):
            openapi_path = "/openapi.json"
    elif openapi_path:
        if env.get("mode") != "existing":
            raise InputError("--openapi-path 仅适用于已有测试环境")
        questions.confirm(f"准备阶段将连接 {env['base_url']} 读取 {openapi_path}，是否继续？")
    if openapi_path:
        progress = "正在检查测试服务的 OpenAPI 契约，整理测试建议……"
    elif from_project:
        progress = "正在根据项目材料分析接口，整理测试建议……"
    else:
        progress = "正在根据接口说明整理测试建议……"
    print(progress, file=sys.stderr, flush=True)
    response = client.prepare_project(
        project_id,
        {
            "environment": value.get("environment"),
            "openapi_path": openapi_path,
            "confirmed_target": value.get("environment", {}).get("base_url")
            if openapi_path
            else None,
            "kind": "suite_from_project" if from_project else "suite",
            "document": None if from_project else document,
            # A project analysis here prepares a new suite for user confirmation.
            # Confirmed local suites are reused in the branch above.
            "regenerate": args.regenerate or from_project,
            "config_path": args.config,
            "scope": scope,
            "branch": branch,
            "allow_dirty": getattr(args, "allow_dirty", False),
            "commit": getattr(args, "base", None) if scope == "commit" else None,
            "include_untracked": getattr(args, "analysis_include_untracked", False),
        },
    )
    if warning := response.get("metadata", {}).get("openapi_warning"):
        print(warning, file=sys.stderr)
    labels = {
        "needs_credentials": "等待测试凭证",
        "needs_data": "等待查询数据来源",
        "insufficient_contract": "需要补充接口信息",
        "out_of_scope": "不在基础只读范围",
    }
    for item in response.get("catalog") or []:
        if item["status"] != "executable":
            print(
                f"未纳入：{item['method']} {item['path']} · "
                f"{labels.get(item['status'], item['status'])} · {item.get('reason', '')}",
                file=sys.stderr,
            )
    if response.get("status") == "needs_input":
        return None, response, None
    suite = validate_suite(response["suite"])
    generated_document = response.get("document_content") if from_project else None
    if from_project:
        if not generated_document or digest(generated_document) != response["metadata"].get(
            "document_digest"
        ):
            raise InputError("生成的接口说明不完整，请重试；项目文件未修改")
        # Preserve any existing user document, including during explicit regeneration.
        reference["document"] = str(
            Path(args.config).parent / ("API.generated-" + digest(generated_document)[:8] + ".md")
        )
        print(
            "以下测试根据现有实现整理，请核对是否符合你的预期；不代表完整业务覆盖。",
            file=sys.stderr,
        )
    print("\n建议执行以下接口测试：", file=sys.stderr)
    if response["metadata"].get("coverage") == "basic_readonly":
        print("本次为基础只读验收，不创建、修改或删除业务数据。", file=sys.stderr)
    for i, test in enumerate(suite.tests, 1):
        print(f"  {i}. {test.method} {test.path}", file=sys.stderr)
    for warning in response["metadata"].get("warnings", []):
        print("说明：" + warning, file=sys.stderr)
    if from_project:
        print("确认后会保存接口说明和可复用的验收文件，之后无需重复生成。", file=sys.stderr)
    return suite, response["metadata"], generated_document


def _print_suite_review(client, project_id, args, scope, branch, count, environment):
    """Show at most five gap suggestions. --yes does not rewrite the existing suite."""
    print(f"现有测试：{count} 项。正在查看可补充的检查……", file=sys.stderr)
    try:
        response = client.prepare_project(
            project_id,
            {
                "kind": "suite_review",
                "environment": environment,
                "regenerate": getattr(args, "change_environment", False),
                "config_path": args.config,
                "scope": scope,
                "branch": branch,
                "commit": getattr(args, "base", None),
                "include_untracked": bool(getattr(args, "analysis_include_untracked", False)),
                "allow_dirty": getattr(args, "allow_dirty", False),
            },
        )
    except Exception:
        print("本次没有 AI 充分性分析，沿用现有套件。", file=sys.stderr)
        return None
    suggestions = (response or {}).get("suggestions") or []
    metadata = (response or {}).get("metadata", {})
    if metadata.get("cache_hit"):
        print("已复用相同环境和审计输入的补测分析。", file=sys.stderr)
    protocol = metadata.get("protocol")
    if not suggestions or protocol != "analysis-tools-v2":
        print((response or {}).get("note") or "沿用现有套件。", file=sys.stderr)
    for index, item in enumerate(suggestions[:5], 1):
        behavior = item.get("behavior") or "补充检查"
        gap = item.get("gap") or ""
        print(f"  建议 {index}. {behavior}：{gap}", file=sys.stderr)
    return response


def _result_summary(data):
    summary = data.get("summary", data)
    quality = summary.get("quality", {}) or data.get("quality", {})
    gate = quality.get("gate", {})
    api = summary.get("api_validation", data.get("api_validation", {}))
    artifacts = summary.get("artifacts", data.get("artifacts", {}))
    lines = [
        f"任务：{data.get('audit_id', '')}",
        f"执行状态：{data.get('status', '')}",
        "交付结论："
        + (
            (quality.get("readable") or {}).get("headline")
            or {"pass": "通过", "fail": "未通过", "inconclusive": "无法判断"}.get(
                gate.get("status"), "尚无有效结论"
            )
        ),
    ]
    analysis = quality.get("analysis") or {}
    if analysis.get("explanation"):
        lines.append("分析说明：" + analysis["explanation"])
    elif analysis.get("note"):
        lines.append(analysis["note"])
    if api.get("executed") is False:
        lines.append(f"接口验收：未取得有效结果（已准备 {api.get('generated_tests', 0)} 项）")
    elif api.get("skipped_tests"):
        lines.append(
            f"接口验收：通过 {api.get('passed_tests', 0)}，失败 {api.get('failed_tests', 0)}，"
            f"未执行 {api['skipped_tests']}（共 {api.get('generated_tests', 0)} 项）"
        )
    else:
        lines.append(f"接口验收：{api.get('passed_tests', 0)}/{api.get('generated_tests', 0)}")
    reasons = gate.get("blocking_reasons", []) + gate.get("inconclusive_reasons", [])
    if api.get("skipped_tests"):
        lines.append(f"未执行：{api['skipped_tests']} 项接口测试，原因见详细报告")
    unmet_conditions = {
        item.get("name") for item in gate.get("conditions", []) if not item.get("satisfied")
    }
    lines += [
        "说明：" + ("未满足：" if reason in unmet_conditions else "") + str(reason)
        for reason in reasons[:6]
    ]
    for item in data.get("local_checks", summary.get("local_checks", [])):
        if item.get("status") in {"skipped", "not_run", "unsupported"}:
            lines.append("未执行：" + str(item.get("name", item)))
    error = data.get("error")
    if error:
        lines.append("执行错误：" + str(error.get("message", error)))
    exported = data.get("report_export", summary.get("report_export", {}))
    if exported.get("status") == "failed":
        lines.append("报告保存提示：" + exported["reason"])
    lines.append(
        "详细报告：" + str(exported.get("markdown") or artifacts.get("report_markdown", "尚未生成"))
    )
    lines.append("查看：audit-harness report --audit-id " + str(data.get("audit_id", "")))
    return "\n".join(lines)


def conclusion_code(data):
    if data.get("status") in {"cancelled", "timed_out", "interrupted"}:
        return 6
    if data.get("status") == "error":
        return 3
    gate = data.get("quality", {}).get("gate", {}).get("status")
    return {"pass": 0, "fail": 1, "inconclusive": 5}.get(gate, 5)


def _format_check(value, *, existing):
    required = value.get("required_tools", list(value["tools"]))
    missing = [name for name in required if not value["tools"].get(name)]
    connection = value["connection"]
    connection_failed = isinstance(connection, dict) and connection.get("status") == "failed"
    title = "配置检查通过"
    if missing:
        title += "，运行工具尚未准备齐全"
    if connection_failed:
        title += "；服务连接检查未通过"
    lines = [
        title,
        "",
        "项目：" + value["project"],
        "[通过] 配置文件：" + value["config"],
        f"[通过] 验收文件：{value['tests']} 项测试",
    ]
    for name, found in value["tools"].items():
        if not found and name not in required:
            lines.append("[无需] " + name + " 命令（已有测试环境不需要）")
        else:
            lines.append(("[已找到] " if found else "[待准备] ") + name + " 命令")
    if isinstance(connection, dict):
        if connection.get("status") == "passed":
            lines.append(f"[通过] 服务就绪检查（HTTP {connection.get('status_code')}）")
            lines.append("说明：连接成功，部署版本尚未核验。")
        elif connection_failed:
            reason = connection.get("reason") or (
                f"HTTP {connection.get('status_code')}，未满足就绪条件"
            )
            lines.append("[未通过] 服务连接：" + reason)
        else:
            lines.append("说明：" + connection.get("reason", "本次未探测服务连接。"))
    elif existing:
        lines.append("说明：本次未探测已有服务；需要时使用 audit-harness check --connect。")
    else:
        lines.append("说明：临时环境会在审计开始后启动，本次未启动属于正常行为。")
    lines.append("本次仅检查配置和工具命令，未运行接口测试。")
    if not missing and not connection_failed:
        lines += ["", "下一步：audit-harness run"]
    return "\n".join(lines)


def _await(client, audit_id, args):
    start, last = time.monotonic(), None
    from app.cli.formatters import format_watch_tick, is_terminal_status

    while time.monotonic() - start <= args.timeout:
        data = client.get_status(audit_id)
        execution = data.get("summary", {}).get("execution", {})
        line = format_watch_tick(data, int(time.monotonic() - start))
        if line != last:
            print(line, file=sys.stderr)
            last = line
        cleanup_done = not execution.get("execution_id") or execution.get("cleanup", {}).get(
            "status"
        ) in {"passed", "failed"}
        if (
            is_terminal_status(data.get("status", ""))
            and not execution.get("worker_id")
            and cleanup_done
        ):
            return client.get_report(audit_id)
        time.sleep(0.5)
    return None


def execute(args, client):
    questions = Questions(args)
    if args.command == "service":
        from app.cli.service_manager import ServiceManager

        return Result(
            ServiceManager(client).operate(
                args.action, authorized_repo=discover(args.repo) if args.action == "start" else None
            )
        )
    repo = discover(args.repo)
    if args.command in {"status", "report", "cancel", "logs"}:
        from app.cli.service_manager import ensure_client

        ensure_client(client, args)
        project = client.register_project(repo)
        audit_id = args.audit_id or client.latest(project["project_id"]).get("audit_id")
        if not audit_id:
            return Result(
                {"project": str(repo), "audit_id": None, "message": "当前项目还没有审计任务"}
            )
        if args.command == "status":
            data = client.get_status(audit_id)
            from app.cli.formatters import format_status

            return Result(data if args.json else f"项目：{repo}\n" + format_status(data))
        if args.command == "cancel":
            return Result(client.cancel_audit(audit_id))
        if args.command == "report":
            data = client.get_report(audit_id)
            if args.full_report or args.output:
                content = client.artifact(audit_id)["content"]
                if args.output:
                    with Path(args.output).expanduser().open("x", encoding="utf-8") as stream:
                        stream.write(content)
                    return Result(
                        {"exported": str(Path(args.output).resolve()), "audit_id": audit_id}
                    )
                return Result(content)
            return Result(data if args.json else _result_summary(data))
        start, seen = time.monotonic(), set()
        while True:
            data = client.events(audit_id)
            if args.json and not args.follow:
                return Result(data)
            for event in data["events"]:
                key = digest(event)
                if key not in seen:
                    print(json.dumps(event, ensure_ascii=False), file=sys.stderr)
                    seen.add(key)
            if not args.follow or data["status"] in {
                "passed",
                "failed",
                "error",
                "cancelled",
                "timed_out",
                "interrupted",
            }:
                return Result(
                    {"audit_id": audit_id, "status": data["status"], "events_seen": len(seen)}
                )
            if time.monotonic() - start > args.timeout:
                return Result({"audit_id": audit_id, "message": "跟踪超时，任务继续执行"}, 4)
            time.sleep(0.5)
    if args.command == "check":
        config, value = _local_check(repo, args.config)
        if args.connect and config.environment.mode == "existing":
            _target_consent(config.environment)
            questions.confirm("确认连接以上测试地址？（仅本次连接检查）")
            from app.cli.service_manager import ensure_client

            ensure_client(client, args)
            project = client.register_project(repo)
            value["connection"] = _connection_check(
                client, project["project_id"], args.config, config.environment.base_url
            )
        return Result(
            value
            if args.json
            else _format_check(value, existing=config.environment.mode == "existing"),
            2 if _check_failure(value) else 0,
        )
    current = load_config(
        repo, args.config
    )  # reject malformed local files before starting services
    scope = selected_scope(args, questions)
    if args.command == "run" and args.base and scope not in {"branch", "commit"}:
        raise InputError("--base 不能与 --full 或 --worktree 同时使用")
    if scope == "commit" and args.include_untracked:
        raise InputError("--base 不包含未提交改动；请使用 --worktree 审计这些改动")
    if scope == "commit":
        # Resolve before starting services or preparing suites. Keep the actual
        # commit fixed even if a symbolic ref moves during user confirmation.
        initial_commit, _ = plan(repo, scope="commit", commit=args.base, config_path=args.config)
        args.base = initial_commit["start_commit"]
        print("审计指定提交（含）到 HEAD 的累计变化；未提交改动不纳入。", file=sys.stderr)
    if scope in {"commit", "worktree"}:
        preflight, _ = plan(
            repo,
            scope=scope,
            commit=args.base if scope == "commit" else None,
            include_untracked=args.include_untracked is not False if scope == "worktree" else False,
            config_path=args.config,
        )
        if not preflight["changed_paths"]:
            return Result(
                {"message": "没有需要审计的改动", "audit_id": None, "scope": scope}
                if args.json
                else "没有需要审计的改动，未创建审计任务。"
            )
    if args.command == "run" and current is None:
        print("首次使用：先准备运行配置和验收文件，确认后继续审计。", file=sys.stderr)
    from app.cli.service_manager import ensure_client

    ensure_client(client, args)
    project = client.register_project(repo)
    project_id = project["project_id"]
    defaults = (
        client.project_environment(project_id).get("environment")
        if hasattr(client, "project_environment")
        else None
    )
    _select_environment(args, questions, current, defaults)
    if getattr(args, "_replace_environment", False):
        defaults = None
    proposal = _project_proposal(repo, args, questions, client, project_id, defaults)
    value, previous = setup_config(repo, args, questions, defaults, proposal)
    args._reuse_auth = current is not None and not (
        args.change_environment or args.environment or args.base_url or args.environment_file
    )
    _configure_auth(args, questions, value, client)
    branch = getattr(args, "base", None) or value.get("comparison_branch")
    generated_compose = None
    if args.generate_compose:
        proposal = client.prepare_project(
            project_id,
            {
                "kind": "compose",
                "document": args.compose_document or args.document,
                "config_path": args.config,
                "regenerate": True,
            },
        )
        env = proposal["environment"]
        generated_compose = env["compose"]["content"]
        compose_path = str(Path(args.config).parent / "compose.yaml")
        env["compose"].pop("content", None)
        env["compose"]["file"] = compose_path
        value["environment"] = env
        value.pop("startup", None)
    if generated_compose is None:
        _validate_config(repo, value)
    initial = None
    if args.command == "run":
        initial, include, branch = _source(repo, scope, args, questions, value)
    args.analysis_include_untracked = include if initial else False
    suite, metadata, generated_document = _candidate_suite(
        repo, args, questions, value, client, project_id, scope, branch
    )

    if suite is None:
        steps = "；".join(dict.fromkeys(metadata.get("next_steps") or []))
        message = (
            "接口清单已整理，暂未开始审计。"
            + steps
            + "\n准备记录："
            + metadata.get("record_path", "")
            + "\n补齐后重新运行原命令即可。"
        )
        return Result(metadata if args.json else message, code=2)

    def verify_preparation():
        if generated_document:
            from app.analysis.discovery import capture_repository
            from app.core.config import get_settings

            if metadata.get("protocol") == "repository-discovery-v1":
                unchanged = digest(
                    capture_repository(repo, get_settings(), scope=scope)
                ) == metadata.get("source_digest")
            else:
                from app.services.project_analysis_service import project_materials

                unchanged = digest(
                    project_materials(repo, scope=scope, purpose="acceptance")
                ) == metadata.get("source_digest")
            if not unchanged:
                raise InputError("整理测试期间项目内容发生变化，请重新准备；项目文件未修改")
        elif metadata and metadata.get("analysis"):
            from app.analysis.inputs import capture
            from app.core.config import get_settings

            _, _, _, current = capture(
                repo,
                get_settings(),
                config_path=args.config,
                scope=scope,
                branch=branch,
                commit=getattr(args, "base", None),
                include_untracked=getattr(args, "analysis_include_untracked", False),
                allow_dirty=getattr(args, "allow_dirty", False),
            )
            if current["source_digest"] != metadata["source_digest"]:
                raise InputError("分析后项目内容已变化，请重新准备；未修改套件")
        elif metadata:
            from app.projects.onboarding import git

            doc = value["acceptance"]["document"]
            material = (
                git(repo, "show", f"HEAD:{doc}", binary=True).decode()
                if scope in {"branch", "commit"} and ".audit-harness" not in Path(doc).parts
                else read_text(repo, doc)
            )
            if digest(material) != metadata["document_digest"]:
                raise InputError("生成后验收依据已变化，请重新准备")

    verify_preparation()
    preview = {
        "project": str(repo),
        "scope": scope,
        "environment": value.get("environment"),
        "tests": len(suite.tests),
        "suite": value["acceptance"]["suite"],
        "suite_source": ("复用已整理的测试建议" if metadata.get("cache_hit") else "本次模型整理")
        if metadata
        else "复用",
        "config": args.config,
    }
    if initial:
        preview.update(
            base_commit=initial["base_commit"],
            head=initial["head"],
            files=len(initial["files"]),
            excluded=initial["excluded_untracked"],
        )
    if args.json:
        print(json.dumps(preview, ensure_ascii=False, indent=2), file=sys.stderr)
    else:
        print("\n本次准备结果：", file=sys.stderr)
        print("运行配置将保存到：" + args.config, file=sys.stderr)
        print("运行环境：" + _environment_label(value.get("environment") or {}), file=sys.stderr)
        if value.get("environment", {}).get("mode") == "existing":
            print(
                "就绪检查："
                + value["environment"]["readiness"]["path"]
                + "；已有服务由你负责启停。",
                file=sys.stderr,
            )
        print(
            "验收文件：" + value["acceptance"]["suite"] + f"（{len(suite.tests)} 项测试）",
            file=sys.stderr,
        )
        if value["acceptance"].get("document"):
            print("接口说明：" + value["acceptance"]["document"], file=sys.stderr)
        if args.command == "init":
            print("本次只保存配置和验收内容，不启动审计。", file=sys.stderr)
        else:
            print(
                "审计范围："
                + {
                    "full": "整个项目",
                    "branch": "分支已提交变更",
                    "worktree": "未提交改动",
                    "commit": "指定提交（含）到 HEAD 的累计变化",
                }[scope],
                file=sys.stderr,
            )
    if metadata or generated_compose is not None:
        if getattr(client, "access_root", None):
            from app.security.files import private_directory, write_private

            candidate = {
                "suite": suite.model_dump(mode="json"),
                "config": value,
                "compose": generated_compose,
                "metadata": metadata,
                "api_document": generated_document,
            }
            destination = private_directory(client.access_root / "candidates") / (
                digest(candidate) + ".json"
            )
            write_private(destination, candidate)
            print("本次准备结果已暂存：" + str(destination), file=sys.stderr)
        if (
            (repo / value["acceptance"]["suite"]).is_file()
            and metadata
            and (not metadata.get("analysis") or metadata["analysis"].get("applied"))
        ):
            old = json.loads(read_text(repo, value["acceptance"]["suite"]))
            print(
                "将替换验收内容：原 "
                + str(len(old.get("tests", [])))
                + " 项 → 新 "
                + str(len(suite.tests))
                + " 项；请核对具体测试内容",
                file=sys.stderr,
            )
    if args.command == "run" and value.get("environment", {}).get("mode") == "existing":
        _target_consent(EnvironmentInput.model_validate(value["environment"]), suite)
    questions.confirm(
        "确认以上配置和测试内容，保存到项目？"
        if args.command == "init"
        else "确认以上测试内容和范围，授权访问所示地址并开始审计？"
        if value.get("environment", {}).get("mode") == "existing"
        else "确认以上测试内容和范围，开始审计？"
    )
    verify_preparation()
    if generated_document:
        document_path = value["acceptance"]["document"]
        if (repo / document_path).exists() and read_text(repo, document_path) != generated_document:
            raise InputError("接口说明文件已存在且内容不同，未覆盖；请重新准备")
        atomic_text(repo, document_path, generated_document)
    if generated_compose is not None:
        import os
        import tempfile

        import yaml

        from app.security.files import inside

        path = inside(repo, repo / value["environment"]["compose"]["file"])
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                yaml.safe_dump(generated_compose, stream, allow_unicode=True)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    if metadata and (not metadata.get("analysis") or metadata["analysis"].get("applied")):
        atomic_json(repo, value["acceptance"]["suite"], suite.model_dump(mode="json"))
        if getattr(client, "access_root", None):
            from app.security.files import private_directory, write_private

            cache = private_directory(client.access_root / "project-preparation")
            write_private(
                cache / (digest(str(repo)) + ".json"),
                {"suite_digest": digest(suite.model_dump(mode="json")), "metadata": metadata},
            )
    config = ProjectConfigInput.model_validate(value)
    if previous is None or value != previous.model_dump(mode="json", exclude_none=True):
        atomic_json(repo, args.config, config.model_dump(mode="json", exclude_none=True))
    if args.command == "init":
        return Result(
            {**preview, "project_id": project_id, "message": "接入配置已保存；尚未启动业务环境"}
        )
    if generated_compose is not None:
        config = _validate_config(repo, value)
    checks = _check_summary(repo, args.config, config, suite)
    failure = _check_failure(checks)
    if failure:
        raise InputError("执行前检查未通过：" + failure + "；配置已保存，准备好后直接重新运行 run")
    if config.environment.mode == "existing":
        checks["connection"] = _connection_check(
            client, project_id, args.config, config.environment.base_url
        )
        failure = _check_failure(checks)
        if failure:
            raise InputError(
                "执行前检查未通过：" + failure + "；未创建审计任务，请修复后重新运行 run"
            )
    print(
        f"执行前检查通过：配置、{checks['tests']} 项验收测试及必要工具已准备好。"
        + (
            "已有测试服务就绪。"
            if config.environment.mode == "existing"
            else "临时环境将在审计中启动。"
        ),
        file=sys.stderr,
    )
    manifest, _ = plan(
        repo,
        scope=scope,
        branch=branch,
        commit=args.base if scope == "commit" else None,
        include_untracked=include,
        allow_dirty=args.allow_dirty,
        config_path=args.config,
    )

    def source_files(m):
        return {n: v for n, v in m["files"].items() if n not in m["audit_material_files"]}

    if (
        initial["head"] != manifest["head"]
        or initial["base_commit"] != manifest["base_commit"]
        or source_files(initial) != source_files(manifest)
    ):
        raise InputError("准备或确认期间代码发生变化，请重新提交")
    if scope == "branch" and manifest["base_commit"] == manifest["head"]:
        raise InputError("当前分支没有相对目标分支的变更")
    if metadata is None and getattr(client, "access_root", None):
        from app.security.files import read_private

        cache = client.access_root / "project-preparation" / (digest(str(repo)) + ".json")
        if cache.is_file():
            history = json.loads(read_private(cache))
            if history["suite_digest"] == digest(suite.model_dump(mode="json")):
                metadata = {**history["metadata"], "source": "generated_reuse", "reused": True}
    payload = {
        "requester_id": "cli",
        "repo": str(repo),
        "project_id": project_id,
        "audit_mode": "full" if scope == "full" else "change",
        "source_scope": scope,
        "comparison_branch": branch,
        "comparison_commit": args.base if scope == "commit" else None,
        "include_untracked": include,
        "allow_dirty": args.allow_dirty,
        "expected_source_digest": manifest["digest"],
        "project_config": args.config,
        "acceptance_suite": suite.model_dump(mode="json"),
        "llm_policy": args.llm_policy,
        "preparation_metadata": metadata
        or {"source": "project_suite", "suite_digest": digest(suite.model_dump(mode="json"))},
    }
    # Overrides are sent as one resolved environment to prevent mixing project defaults.
    payload["environment"] = config.environment.model_dump(mode="json")
    if config.environment.mode == "existing":
        payload["confirmed_target"] = config.environment.base_url
    if (
        config.startup
        and config.environment.mode == "temporary"
        and config.environment.provider == "legacy"
    ):
        payload.update(startup_command=config.startup.command, service_port=config.startup.port)
    if args.runtime:
        payload["runtime"] = config.runtime.model_dump(mode="json")
    if args.llm_policy == "mock":
        payload["llm_mock_profile"] = "generic-agent"
    result = client.create_audit(payload)
    print("已提交任务：" + result["audit_id"], file=sys.stderr)
    from app.cli.browser import automatic, open_workbench

    if hasattr(client, "server") and automatic(args):
        open_workbench(client, result["audit_id"])
    if args.detach:
        return Result(
            {
                **result,
                "scope": scope,
                "input_digest": manifest["digest"],
                "delivery_verdict": "尚未执行",
            }
        )
    try:
        report = _await(client, result["audit_id"], args)
    except KeyboardInterrupt:
        print(
            "已退出追踪，任务继续执行：audit-harness status --audit-id " + result["audit_id"],
            file=sys.stderr,
        )
        return Result({**result, "tracking_interrupted": True}, 130)
    if report is None:
        return Result({**result, "message": "等待超时，任务继续执行"}, 4)
    return Result(report if args.json else _result_summary(report), conclusion_code(report))
