"""Compile positive, read-only checks from declared OpenAPI contracts."""

import re

from app.analysis.interface_draft import DiscoveredInterface
from app.analysis.openapi_index import MATERIAL, resolve, success_schemas
from app.schemas.acceptance_test import JsonAssertion
from app.schemas.api_schema import ApiEndpoint


def credential_ready(operation, headers):
    security = operation["security"]
    if not isinstance(security, list):
        return False
    if not security or {} in security:
        return True
    schemes = operation["document"].get("components", {}).get("securitySchemes", {})

    def header(name):
        scheme = resolve(schemes.get(name), operation["document"])
        if scheme.get("type") == "apiKey" and scheme.get("in") in {"header", "cookie"}:
            return "Cookie" if scheme["in"] == "cookie" else scheme.get("name")
        if scheme.get("type") in {"http", "oauth2", "openIdConnect"}:
            return "Authorization"
        return None

    return any(
        all((header(name) or "").lower() in headers for name in alternative)
        for alternative in security
        if isinstance(alternative, dict)
    )


def response_checks(operation):
    document = operation["document"]
    for code, schema in success_schemas(operation):
        kind = schema.get("type")
        if kind not in ("array", "object", "string", "integer", "number", "boolean", "null"):
            continue
        checks = [JsonAssertion(path="$", operator="type", expected=kind)]
        if kind == "object":
            for name in (schema.get("required") or [])[:30]:
                if not isinstance(name, str) or not re.fullmatch(r"[\w-]+", name):
                    continue
                field = resolve(schema.get("properties", {}).get(name), document)
                field_type = field.get("type")
                if field_type in (
                    "array",
                    "object",
                    "string",
                    "integer",
                    "number",
                    "boolean",
                    "null",
                ):
                    checks.append(JsonAssertion(path=name, operator="type", expected=field_type))
                else:
                    checks.append(JsonAssertion(path=name, operator="exists"))
        return int(code), checks
    return None


def merge_openapi_baseline(draft, operations, connection, read_files):
    """Give the contract control of eligibility and baseline assertions."""
    suggestions = {f"{row.method} {row.path}": row for row in draft.api_schema.endpoints}
    headers = {name.lower() for name in connection["configured_auth_headers"]}
    endpoints, catalog = [], []
    for key, operation in sorted(operations.items()):
        method, path = key.split(" ", 1)
        if method != "GET":
            catalog.append(
                DiscoveredInterface(
                    method=method,
                    path=path,
                    status="out_of_scope",
                    evidence=[MATERIAL],
                )
            )
            continue
        proposal = suggestions.get(key)
        bindings = [binding for binding in draft.read_bindings if binding.target == key]
        checks = response_checks(operation)
        proposal_refs = set(draft.evidence.get(key, [])) - {MATERIAL}
        if (
            not checks
            and proposal
            and proposal.response_mode == "json"
            and proposal_refs
            and proposal_refs <= read_files
            and 200 <= proposal.expected_status < 300
            and str(proposal.expected_status) in operation["responses"]
            and (proposal.assertions or proposal.expected_json or proposal.required_paths)
        ):
            checks = proposal.expected_status, list(proposal.assertions)
        declared = [
            resolve(parameter, operation["document"])
            for group in operation["parameters"]
            for parameter in (group if isinstance(group, list) else [None])
        ]
        query_fields = {binding.target_field for binding in bindings}
        needs_data = (
            ("{" in path and "path" not in query_fields)
            or any(not param for param in declared)
            or any(
                param.get("required")
                and (
                    param.get("in") not in {"query", "path"}
                    or (param["in"] == "query" and f"query.{param.get('name')}" not in query_fields)
                    or (param["in"] == "path" and "path" not in query_fields)
                )
                for param in declared
            )
        )
        status, reason = "executable", "由 OpenAPI 契约生成基础断言。"
        if not checks or operation["request_body"]:
            status, reason = (
                "insufficient_contract",
                "缺少可编译的成功 JSON 响应契约，或请求需要请求体。",
            )
        elif not credential_ready(operation, headers):
            status, reason = "needs_credentials", "缺少契约声明的认证请求头。"
        elif needs_data:
            status, reason = "needs_data", "缺少必填参数的可执行绑定。"
        declared_security = operation["security"]
        authentication = (
            "OpenAPI 声明需要认证"
            if isinstance(declared_security, list)
            and declared_security
            and {} not in declared_security
            else "none"
        )
        if status == "executable":
            code, assertions = checks
            if proposal:
                assertions.extend(a for a in proposal.assertions if a not in assertions)
            endpoints.append(
                ApiEndpoint(
                    name=proposal.name if proposal else key,
                    method="GET",
                    path=path,
                    expected_status=code,
                    assertions=assertions,
                    expected_json=proposal.expected_json if proposal else {},
                    required_paths=proposal.required_paths if proposal else [],
                )
            )
        catalog.append(
            DiscoveredInterface(
                method=method,
                path=path,
                status=status,
                authentication=authentication,
                reason=reason,
                evidence=[MATERIAL],
            )
        )
    return endpoints, catalog
