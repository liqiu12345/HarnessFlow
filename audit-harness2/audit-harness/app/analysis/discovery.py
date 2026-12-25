"""Budgeted first-use discovery over a frozen, sanitized repository view."""

import asyncio
import json
from pathlib import Path

from app.analysis.controller import AnalysisWorkspace, readable_path
from app.analysis.discovery_materials import source_group
from app.analysis.openapi_index import MATERIAL, sanitize_openapi
from app.core.exceptions import LlmError
from app.projects.onboarding import git, read_text
from app.services.project_analysis_service import sanitized_materials

HTTP_SOURCE_SUFFIXES = {
    ".java",
    ".kt",
    ".cs",
    ".go",
    ".rb",
    ".php",
    ".vue",
    ".svelte",
    ".http",
    ".rest",
}

PROTOCOL = "repository-discovery-v1"
LIMITS = dict(model_requests=4, tool_calls=12, tool_chars=6000, input_chars=24000, seconds=90)


def capture_repository(repo, settings, *, scope="full"):
    """Index all safe tracked inputs; budgets bound capture, never favor shallow scripts."""
    repo = Path(repo).resolve()
    committed = scope in {"branch", "commit"}
    args = (
        ("ls-tree", "-r", "--name-only", "-z", "HEAD")
        if committed
        else ("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    )
    names = sorted(
        {
            n
            for n in git(repo, *args).split("\0")
            if n
            and readable_path(n, extra_suffixes=HTTP_SOURCE_SUFFIXES)
            and ".audit-harness" not in Path(n).parts
        }
    )
    files, skipped, size = {}, [], 0
    if len(names) > 5000:
        raise ValueError("项目安全文本文件超过 5000 个，请收敛审计目录后重试")
    for name in names:
        try:
            if committed:
                if int(git(repo, "cat-file", "-s", "HEAD:" + name)) > 200000:
                    skipped.append(name)
                    continue
                text = git(repo, "show", "HEAD:" + name, binary=True).decode()
            else:
                text = read_text(repo, name, 200000)
            if "\0" in text:
                continue
            size += len(text)
            if size > 10_000_000:
                raise ValueError("项目分析材料超过 1000 万字符，请收敛审计目录后重试")
            files[name] = text
        except (OSError, UnicodeError):
            skipped.append(name)
        except ValueError as exc:
            if "1000 万" in str(exc):
                raise
            skipped.append(name)
    if not files:
        raise ValueError("没有可分析的安全文本材料，请补充项目说明")
    return {"files": files, "skipped": skipped}


class DiscoveryWorkspace(AnalysisWorkspace):
    def __init__(self, repo, files):
        super().__init__(repo, files=files, limits=LIMITS, extra_suffixes=HTTP_SOURCE_SUFFIXES)
        self.read_files = set()

    def _read(self, args):
        result = super()._read(args)
        if result.get("text") or result.get("truncated"):
            self.read_files.add(args["path"])
        return result

    def execute(self, name, arguments):
        if name not in {"list_materials", "search_code", "read_source"}:
            return {"error": "first-use discovery only permits repository read tools"}
        return super().execute(name, arguments)


async def discover(
    repo,
    settings,
    provider,
    raw,
    prompt,
    schema,
    *,
    connection=None,
    feedback=None,
    final_issue=None,
    operation_keys=(),
    contract_facts=None,
    seed_sources=False,
    binding_gaps=(),
):
    files = sanitized_materials(raw, settings)["files"]
    if MATERIAL in raw["files"]:
        files[MATERIAL] = sanitize_openapi(raw["files"][MATERIAL], settings)
    workspace = DiscoveryWorkspace(repo, files)
    if not callable(getattr(provider, "discover", None)):
        # Compatibility for injected/legacy providers; production supports tools.
        material = {}
        remaining = 24000
        for name in sorted(files, key=lambda n: (len(Path(n).parts), n)):
            part = files[name][: min(3000, remaining)]
            if not part:
                break
            material[name] = part
            remaining -= len(part)
        value = await provider.generate_json(
            system_prompt=prompt,
            user_prompt=json.dumps(
                {"materials": {"files": material}, "output_schema": schema}, ensure_ascii=False
            ),
        )
        return value, set(material), []
    # The initial tree is a hint, not the full selection. Tools can page/search all files.
    directories = sorted({str(Path(n).parent) for n in files})
    context = {
        "protocol": PROTOCOL,
        "directories": directories[:100],
        "directory_count": len(directories),
        "file_count": len(files),
        "provided_contracts": [n for n in files if n == "audit-input/openapi.json"],
        "environment": connection or {},
        "output_schema": schema,
        "limits": LIMITS,
    }
    if operation_keys:
        context["openapi_operations"] = operation_keys
    if contract_facts:
        # Leave room for the tool transcript and the final output schema.
        selected = {}
        for key, facts in contract_facts.items():
            if len(json.dumps({**selected, key: facts}, ensure_ascii=False)) > 4500:
                continue
            selected[key] = facts
        context["openapi_binding_facts"] = selected
    if binding_gaps:
        context["binding_gaps"] = binding_gaps
    if feedback is not None:
        context["execution_feedback"] = feedback
    if seed_sources:
        selected_sources = source_group(files, has_contract=bool(operation_keys))
        if selected_sources:
            context["source_group"] = selected_sources
            workspace.read_files.update(selected_sources)
    transcript = []
    partial = None
    try:
        async with asyncio.timeout(LIMITS["seconds"]):
            for turn in range(LIMITS["model_requests"]):
                allow = (
                    partial is None
                    and turn < LIMITS["model_requests"] - 1
                    and workspace.calls < LIMITS["tool_calls"]
                )
                response = await provider.discover(
                    transcript, context=context, system_prompt=prompt, allow_tools=allow
                )
                if not isinstance(response, dict):
                    raise ValueError("接口分析返回格式无效")
                if "final" in response:
                    if not isinstance(response["final"], dict):
                        raise ValueError("接口分析未返回结构化对象，请重试")
                    value = response["final"]
                    issue = final_issue(value) if final_issue else None
                    if issue and partial is None and turn + 1 < LIMITS["model_requests"]:
                        partial = value
                        context["submission_feedback"] = {
                            "issue": issue,
                            "instruction": (
                                "优先核实应用入口和挂载。仅提交证据充分的接口；"
                                "无法确认时返回 api_schema.endpoints 空数组并保留发现清单。"
                            ),
                        }
                        continue
                    if issue and seed_sources and partial is None:
                        # The final tool turn can still yield a catalog-only answer.
                        # Give compilation its own compact, tool-free response.
                        partial = value
                        compilation_context = {
                            key: context[key]
                            for key in (
                                "source_group",
                                "openapi_binding_facts",
                                "openapi_operations",
                                "environment",
                            )
                            if key in context
                        }
                        compilation_context["discovered"] = {
                            "catalog": (value.get("catalog") or [])[:20]
                            if isinstance(value.get("catalog"), list)
                            else [],
                            "coverage_notes": (value.get("coverage_notes") or [])[:10]
                            if isinstance(value.get("coverage_notes"), list)
                            else [],
                        }
                        response = await provider.discover(
                            transcript,
                            context=compilation_context,
                            system_prompt=(
                                "将已查证的只读 JSON 接口和参数链路转换成可执行草稿。"
                                "只返回 JSON 对象，顶层必须包含 "
                                "api_schema、evidence、read_bindings。"
                                "api_schema.endpoints 是数组，"
                                "每项含 name、method、path、expected_status，"
                                "可含 assertions（path、operator、expected）。"
                                "evidence 将 METHOD /path 映射到已读文件列表。"
                                "read_bindings 每项含 source、target（METHOD /path）、variable、"
                                "json_path、target_field、template、response_evidence。"
                                "用 {{变量名}} 表示动态模板参数，不猜测固定 ID。"
                                "保留有依据的上游和下游，最多十个接口。无需重写 catalog 或说明。"
                            ),
                            allow_tools=False,
                        )
                        compiled = response.get("final")
                        if isinstance(compiled, dict) and not final_issue(compiled):
                            return {**partial, **compiled}, workspace.read_files, workspace.trace
                    if issue and partial is not None and not value.get("catalog"):
                        value = partial
                    return value, workspace.read_files, workspace.trace
                calls = response.get("tool_calls") or []
                if (
                    not isinstance(calls, list)
                    or len(calls) > LIMITS["tool_calls"]
                    or any(
                        not isinstance(c, dict) or not isinstance(c.get("name"), str) for c in calls
                    )
                ):
                    raise ValueError("模型工具请求格式或数量无效，未执行项目操作")
                if not calls or not allow:
                    break
                transcript.append({"tool_calls": calls})
                results = [
                    workspace.execute(c.get("name"), c.get("arguments") or {})
                    for c in calls[: LIMITS["tool_calls"]]
                ]
                transcript.append({"tool_results": results})
    except TimeoutError:
        if partial is not None:
            return partial, workspace.read_files, workspace.trace
        raise ValueError("接口分析超时，未保存套件；请缩小材料范围后重试") from None
    except LlmError:
        if partial is None:
            raise
    if partial is not None:
        return partial, workspace.read_files, workspace.trace
    raise ValueError("接口分析达到预算上限，未保存套件；请缩小材料范围或提供接口说明后重试")
