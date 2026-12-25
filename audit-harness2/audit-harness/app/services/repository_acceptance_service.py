"""Discover interfaces separately from compiling a confirmable, read-only suite."""

import json

from app.analysis.discovery import PROTOCOL, capture_repository, discover
from app.analysis.discovery_materials import source_group
from app.analysis.interface_draft import (
    BASELINE_WARNING,
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    AcceptanceDraft,
    draft_structure_issue,
    normalize_draft,
)
from app.analysis.openapi_index import MATERIAL, binding_facts, index_openapi
from app.api_testing.suite_validator import validate_suite
from app.core.exceptions import LlmError
from app.projects.onboarding import digest, read_text
from app.security.files import private_directory, read_private, write_private
from app.services.interface_compilation import compile_draft
from app.services.project_analysis_service import project_materials, sanitized_materials

COMPILER_VERSION = "basic-read-compiler-v7"


def merge_binding_supplement(value, supplement):
    original, extra = normalize_draft(value), normalize_draft(supplement)
    endpoints = {f"{e.method} {e.path}": e for e in original.api_schema.endpoints}
    additions = {
        f"{e.method} {e.path}": e
        for e in extra.api_schema.endpoints
        if f"{e.method} {e.path}" not in endpoints
    }
    catalog = {f"{row.method} {row.path}": row for row in original.catalog}
    for row in extra.catalog:
        key = f"{row.method} {row.path}"
        if key in additions and (
            key not in catalog or catalog[key].status in {"insufficient_contract", "needs_data"}
        ):
            catalog[key] = row
    for key in additions:
        row = catalog.get(key)
        if row and row.status in {"insufficient_contract", "needs_data"} and "{" not in row.path:
            catalog[key] = row.model_copy(update={"status": "executable"})
    bindings = {
        (b.target, b.target_field, b.variable): b
        for b in [*original.read_bindings, *extra.read_bindings]
    }
    return {
        **value,
        "api_schema": {
            **original.api_schema.model_dump(),
            "endpoints": [e.model_dump() for e in (endpoints | additions).values()],
        },
        "catalog": [row.model_dump() for row in catalog.values()],
        "evidence": extra.evidence | original.evidence,
        "route_evidence": extra.route_evidence | original.route_evidence,
        "read_bindings": [b.model_dump() for b in bindings.values()],
    }


class RepositoryAcceptanceService:
    def __init__(self, settings, provider):
        self.settings, self.provider = settings, provider

    async def _analyze(self, repo, raw, scope, connection, operations):
        facts = binding_facts(operations)
        keys = sorted(operations)[:60]
        if callable(getattr(self.provider, "generate_json", None)):
            try:
                selected = project_materials(repo, scope=scope, purpose="acceptance")
            except ValueError:
                selected = {"files": {}}
            selected = sanitized_materials(selected, self.settings)
            excerpts = source_group(
                sanitized_materials(raw, self.settings)["files"], has_contract=bool(operations)
            )
            context = {
                "materials": {"files": {}},
                "environment": connection,
                "openapi_operations": keys,
                "openapi_binding_facts": {},
                "output_schema": AcceptanceDraft.model_json_schema(),
            }
            for key, fact in facts.items():
                selected_facts = context["openapi_binding_facts"]
                selected_facts[key] = fact
                if len(json.dumps(selected_facts, ensure_ascii=False)) > 4500:
                    del selected_facts[key]
            files = context["materials"]["files"]
            material = {**excerpts, **selected["files"]}
            for name, content in material.items():
                if name not in raw["files"]:
                    continue
                files[name] = content
                if len(json.dumps(context, ensure_ascii=False)) > 68000:
                    del files[name]
            if files or operations:
                try:
                    value = await self.provider.generate_json(
                        system_prompt=SYSTEM_PROMPT
                        + (
                            "\n直接根据 materials.files 和契约事实输出完整草稿。"
                            "已确定的取值关系必须逐条写入 read_bindings。"
                            "多级查询复用所有上游变量。"
                        ),
                        user_prompt=json.dumps(context, ensure_ascii=False),
                    )
                except LlmError:
                    if not callable(getattr(self.provider, "discover", None)):
                        raise
                else:
                    if draft_structure_issue(value) is None or not callable(
                        getattr(self.provider, "discover", None)
                    ):
                        if draft_structure_issue(value) is not None:
                            return value, set(files), []
                        return await self._complete_bindings(
                            repo, raw, connection, operations, value, set(files), facts, keys
                        )
        return await discover(
            repo,
            self.settings,
            self.provider,
            raw,
            SYSTEM_PROMPT,
            AcceptanceDraft.model_json_schema(),
            connection=connection,
            final_issue=draft_structure_issue,
            operation_keys=keys,
            contract_facts=facts,
            seed_sources=True,
        )

    async def _complete_bindings(
        self, repo, raw, connection, operations, value, read_files, facts, keys
    ):
        if not callable(getattr(self.provider, "discover", None)):
            return value, read_files, []
        evidence = read_files | ({MATERIAL} if operations else set())
        try:
            draft, suite, _, _ = await compile_draft(
                value, evidence, connection, operations=operations
            )
        except ValueError:
            return value, read_files, []
        original_paths = {t.path for t in suite.tests} if suite else set()
        gaps = [
            f"GET {row.path}"
            for row in draft.catalog
            if row.method == "GET"
            and row.path not in original_paths
            and row.status in {"needs_data", "insufficient_contract"}
        ][:10]
        if not gaps:
            return value, read_files, []
        try:
            supplement, added_files, trace = await discover(
                repo,
                self.settings,
                self.provider,
                raw,
                SYSTEM_PROMPT
                + (
                    "\n本轮补查 binding_gaps 中遗漏的基础 GET、动态接口及其上游。"
                    "基础 GET 查证响应并补齐断言；动态接口查证参数来源并提交绑定。"
                ),
                AcceptanceDraft.model_json_schema(),
                connection=connection,
                operation_keys=keys,
                contract_facts=facts,
                seed_sources=True,
                binding_gaps=gaps,
            )
            merged = merge_binding_supplement(value, supplement)
            _, revised, _, _ = await compile_draft(
                merged, evidence | added_files, connection, operations=operations
            )
        except (ValueError, LlmError):
            return value, read_files, []
        revised_paths = {t.path for t in revised.tests} if revised else set()
        if original_paths < revised_paths and any(key[4:] in revised_paths for key in gaps):
            return merged, read_files | added_files, trace
        return value, read_files, trace

    async def generate(
        self,
        repo,
        *,
        scope="full",
        regenerate=False,
        environment=None,
        openapi=None,
        openapi_file=None,
    ):
        raw = capture_repository(repo, self.settings, scope=scope)
        source_digest = digest(raw)
        local = openapi_file or "openapi.json"
        if openapi is None:
            openapi = raw["files"].get(local)
            if openapi is None and openapi_file and scope not in {"branch", "commit"}:
                try:
                    openapi = read_text(repo, local)
                except (OSError, ValueError):
                    pass
        operations = index_openapi(openapi)
        if operations:
            raw["files"][MATERIAL] = openapi
        connection = {
            "mode": environment.mode if environment else "temporary",
            "configured_auth_headers": sorted(environment.auth_refs) if environment else [],
        }
        metadata = {
            "model": self.settings.llm_model,
            "model_base_url": self.settings.llm_base_url,
            "temperature": self.settings.llm_temperature,
            "prompt_version": PROMPT_VERSION,
            "source": "repository_draft",
            "basis": "implementation_draft",
            "coverage": "basic_readonly",
            "source_digest": source_digest,
            "material_digest": digest(raw),
            "scope": scope,
            "protocol": PROTOCOL,
            "connection": connection,
        }
        if operations:
            metadata["openapi_operations"] = len(operations)
        elif openapi is not None or openapi_file:
            metadata["openapi_warning"] = "接口契约缺失或不受支持，已改用项目材料查证。"
        key = digest({"repo": str(repo.resolve()), **metadata})
        root = private_directory(self.settings.workspace_root.parent / "acceptance-drafts")
        proposal_key = digest(
            {
                "repo": str(repo.resolve()),
                **{k: v for k, v in metadata.items() if k != "connection"},
            }
        )
        proposal_path = root / (proposal_key + ".proposal.json")
        path = root / (digest([key, COMPILER_VERSION]) + ".compiled.json")
        metadata["compiler_version"] = COMPILER_VERSION
        hit = path.is_file() and not regenerate
        if hit:
            result = json.loads(read_private(path))
        else:
            proposal_hit = proposal_path.is_file() and not regenerate
            if proposal_hit:
                value = json.loads(read_private(proposal_path))
                proposal_hit = draft_structure_issue(value) is None
            if not proposal_hit:
                try:
                    value, read_files, trace = await self._analyze(
                        repo, raw, scope, connection, operations
                    )
                except (ValueError, LlmError):
                    if not operations:
                        raise
                    value, read_files, trace = {}, set(), []
                value["_read_files"] = sorted(read_files)
                value["_trace"] = trace
            if len(json.dumps(value, ensure_ascii=False)) > self.settings.max_api_document_chars:
                raise ValueError("生成的验收建议过长，请缩小分析范围")
            issue = draft_structure_issue(value)
            if not proposal_hit:
                if issue:
                    record = root / (proposal_key + ".incomplete.json")
                    write_private(record, value)
                else:
                    write_private(proposal_path, value)
            if issue:
                catalog = (
                    [
                        {**row, "status": "insufficient_contract", "reason": issue}
                        if isinstance(row, dict) and row.get("status") != "out_of_scope"
                        else row
                        for row in (value.get("catalog") or [])
                    ]
                    if isinstance(value.get("catalog"), list)
                    else []
                )
                notes = value.get("coverage_notes")
                value = {
                    **value,
                    "catalog": catalog,
                    "api_schema": {
                        "endpoints": [],
                        "missing_fields": [
                            issue,
                            *(note for note in notes if isinstance(note, str)),
                        ]
                        if isinstance(notes, list)
                        else [issue],
                    },
                }
            metadata["analysis_cache_hit"] = proposal_hit
            read_files = set(value.get("_read_files") or []) & raw["files"].keys()
            if operations:
                read_files.add(MATERIAL)
            metadata["files"] = sorted(read_files)
            metadata["trace"] = value.get("_trace") or []
            metadata["skipped_files"] = raw["skipped"]
            draft, suite, next_steps, missing_endpoint_evidence = await compile_draft(
                value, read_files, connection, operations=operations
            )
            schema = draft.api_schema
            metadata["catalog"] = [row.model_dump() for row in draft.catalog]
            if suite is None:
                if missing_endpoint_evidence and not draft.catalog:
                    raise ValueError("暂时没有具备已读文件依据的接口，请补充项目说明后重试。")
                result = {
                    "status": "needs_input",
                    "suite": None,
                    "catalog": [row.model_dump() for row in draft.catalog],
                    "next_steps": next_steps
                    or [row.reason for row in draft.catalog if row.reason]
                    or ["补充接口说明或收敛分析范围后重新准备。"],
                    "metadata": metadata,
                    "requires_confirmation": True,
                }
                record = root / (proposal_key + ".discovery.json")
                write_private(record, result)
                result["record_path"] = str(record)
                return result
            lines = [
                "# 接口验收说明（项目分析草稿）",
                "",
                BASELINE_WARNING,
                "",
                draft.explanation,
                "",
                "## 测试范围",
                "",
            ]
            for endpoint in schema.endpoints:
                key = endpoint.method + " " + endpoint.path
                lines += [
                    "### " + key,
                    "",
                    "依据：" + "、".join(draft.evidence[key]),
                    "",
                    "```json",
                    json.dumps(endpoint.model_dump(mode="json"), ensure_ascii=False, indent=2),
                    "```",
                    "",
                ]
            lines += [
                "## 查询数据引用",
                "",
                "```json",
                json.dumps(
                    [b.model_dump() for b in draft.read_bindings], ensure_ascii=False, indent=2
                ),
                "```",
                "",
            ]
            lines += ["## 待核实与范围说明", ""] + ["- " + w for w in schema.warnings]
            document = "\n".join(lines) + "\n"
            if len(document) > self.settings.max_api_document_chars:
                raise ValueError("生成的接口说明过长，请缩小分析范围")
            result = {
                "status": "ready",
                "catalog": [row.model_dump() for row in draft.catalog],
                "suite": suite.model_dump(mode="json"),
                "schema": schema.model_dump(mode="json"),
                "document_content": document,
                "explanation": draft.explanation,
                "evidence": draft.evidence,
                "read_bindings": [b.model_dump() for b in draft.read_bindings],
                "metadata": {
                    **metadata,
                    "document_digest": digest(document),
                    "suite_digest": digest(suite.model_dump(mode="json")),
                    "warnings": schema.warnings,
                    "coverage_notes": draft.coverage_notes,
                },
                "requires_confirmation": True,
            }
            if (
                len(json.dumps(result, ensure_ascii=False))
                > 4 * self.settings.max_api_document_chars
            ):
                raise ValueError("生成的验收文件过长，请缩小分析范围")
            if not issue:
                write_private(path, result)
        validate_suite(result["suite"])
        result["metadata"]["cache_hit"] = hit
        return result
