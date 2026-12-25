"""Compile a repository analysis draft against evidence and connection facts."""

from app.analysis.interface_draft import BASELINE_WARNING, DiscoveredInterface, normalize_draft
from app.analysis.openapi_index import MATERIAL, response_fields
from app.api_testing.schema_validator import ApiSchemaValidator
from app.services.basic_acceptance import build_basic_suite
from app.services.openapi_baseline import merge_openapi_baseline


def evidence_read(names, read_files):
    return bool(names) and set(names) <= read_files


async def compile_draft(value, read_files, connection, *, operations=None):
    draft = normalize_draft(value)
    draft.catalog = [row for row in draft.catalog if evidence_read(row.evidence, read_files)]
    catalog_evidence = {f"{row.method} {row.path}": row.evidence for row in draft.catalog}
    schema = draft.api_schema
    missing_endpoint_evidence = []
    if not operations and len(schema.endpoints) > 10:
        raise ValueError("首次验收建议最多包含 10 个接口，请收敛范围")
    supported = []
    if operations:
        fields = {
            key: response_fields(operation)
            for key, operation in operations.items()
            if key.startswith("GET ")
        }
        verified = []
        for binding in draft.read_bindings:
            refs = set(binding.response_evidence)
            field_type = fields.get(binding.source, {}).get(binding.json_path.removeprefix("$."))
            if refs == {MATERIAL} and (
                not field_type or (binding.value_type and binding.value_type != field_type)
            ):
                schema.warnings.append(
                    f"本次未使用 {binding.target} 的绑定：提取字段与 OpenAPI 响应不一致。"
                )
                continue
            verified.append(binding)
        draft.read_bindings = verified
    blocked_bindings = {
        binding.target
        for binding in draft.read_bindings
        if binding.response_evidence and not evidence_read(binding.response_evidence, read_files)
    }
    draft.read_bindings = [
        binding for binding in draft.read_bindings if binding.target not in blocked_bindings
    ]
    if operations:
        for endpoint in schema.endpoints:
            key = f"{endpoint.method} {endpoint.path}"
            if key not in operations:
                schema.warnings.append(f"本次不测 {key}：方法或路径不在 OpenAPI 契约中。")
        schema.endpoints, draft.catalog = merge_openapi_baseline(
            draft, operations, connection, read_files
        )
        targets = {f"{e.method} {e.path}" for e in schema.endpoints}
        draft.read_bindings = [b for b in draft.read_bindings if b.target in targets]
    evidence = {}
    for endpoint in schema.endpoints:
        key = endpoint.method + " " + endpoint.path
        if operations and key not in operations:
            schema.warnings.append(f"本次不测 {key}：方法或路径不在 OpenAPI 契约中。")
            continue
        names = draft.evidence.get(key) or catalog_evidence.get(key, [])
        route_refs = set(draft.route_evidence.get(key, []))
        read = list(dict.fromkeys(name for name in names if name in read_files))
        if not operations and (
            key in blocked_bindings or (route_refs and not evidence_read(route_refs, read_files))
        ):
            reason = "参数来源或路由引用未在本次查证中读取"
            schema.warnings.append(f"本次不测 {key}：{reason}。")
            for row in draft.catalog:
                if row.method + " " + row.path == key:
                    row.status, row.reason = "insufficient_contract", reason
            continue
        if operations:
            route_refs.intersection_update(read_files)
            read.append(MATERIAL)
        if not read and not route_refs:
            missing_endpoint_evidence.append(key)
            schema.warnings.append("本次不测 " + key + "：没有实际读取的文件依据。")
            continue
        unread = sorted(set(names) - set(read))
        if unread:
            schema.warnings.append(key + " 的间接引用未读取，不作为验收依据：" + "、".join(unread))
        evidence[key] = sorted(set(read) | route_refs)
        supported.append(endpoint)

    schema.endpoints = supported
    draft.evidence = evidence
    existing_keys = {row.method + " " + row.path for row in draft.catalog}
    for endpoint in schema.endpoints:
        endpoint_key = endpoint.method + " " + endpoint.path
        if endpoint_key not in existing_keys:
            draft.catalog.append(
                DiscoveredInterface(
                    method=endpoint.method,
                    path=endpoint.path,
                    status="executable",
                    evidence=evidence[endpoint_key],
                )
            )
    by_key = {row.method + " " + row.path: row for row in draft.catalog}
    if not operations:
        bound_targets = {binding.target for binding in draft.read_bindings}
        for row in draft.catalog:
            if row.status == "needs_data" and f"{row.method} {row.path}" in bound_targets:
                row.status, row.reason = "executable", "执行时从已声明的上游查询提取样本。"
            requires_credentials = row.requires_credentials()
            if row.status == "needs_credentials" and (
                row.auth_requirement == "none" or connection["configured_auth_headers"]
            ):
                row.status, row.reason = (
                    "executable",
                    "使用用户配置的测试凭证；是否有效由就绪检查验证。",
                )
            if (
                requires_credentials
                and not connection["configured_auth_headers"]
                and row.status != "out_of_scope"
            ):
                row.status, row.reason = (
                    "needs_credentials",
                    "需要认证；请使用已有测试环境并配置测试凭证。",
                )
                schema.endpoints = [
                    e
                    for e in schema.endpoints
                    if e.method + " " + e.path != row.method + " " + row.path
                ]
    schema.endpoints = [
        e for e in schema.endpoints if by_key[e.method + " " + e.path].status == "executable"
    ]
    if schema.endpoints:
        ApiSchemaValidator().validate(schema)
    next_steps = list(schema.missing_fields)
    schema.warnings.extend("本次未覆盖：" + item for item in schema.missing_fields)
    schema.missing_fields = []
    schema.warnings.insert(0, BASELINE_WARNING)
    schema.warnings.append("基础只读验收不覆盖创建、修改、删除及外部模型生成。")
    try:
        suite = await build_basic_suite(schema, draft.read_bindings) if schema.endpoints else None
    except ValueError as exc:
        if "暂时没有可执行" not in str(exc):
            raise
        suite = None
    executable = {t.method + " " + t.path for t in suite.tests} if suite else set()
    reasons = {
        key: warning.removeprefix(f"本次不测 {key}：").rstrip("。")
        for key in by_key
        for warning in schema.warnings
        if warning.startswith(f"本次不测 {key}：")
    }
    for row in draft.catalog:
        if row.method != "GET":
            row.status, row.reason = "out_of_scope", "基础只读验收不执行写入请求。"
        if row.status == "executable" and row.method + " " + row.path not in executable:
            row.status, row.reason = (
                "needs_data",
                reasons.get(
                    row.method + " " + row.path,
                    "未确定可执行的只读参数来源，或不属于本次只读子集。",
                ),
            )
    return draft, suite, next_steps, missing_endpoint_evidence
