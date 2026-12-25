"""Basic read-only flows acquire arbitrary identifiers from existing query results."""

import httpx
import pytest

from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
from app.api_testing.suite_validator import validate_suite
from app.quality.project_gate import evaluate_project_gate
from app.schemas.acceptance_test import AcceptanceTestSuite
from app.schemas.api_schema import ApiSchemaDocument
from app.services.basic_acceptance import ReadBinding, build_basic_suite


def contract(resource):
    return ApiSchemaDocument.model_validate(
        {
            "endpoints": [
                {
                    "name": "列表",
                    "method": "GET",
                    "path": f"/{resource}",
                    "expected_json": {"items": []},
                },
                {
                    "name": "详情",
                    "method": "GET",
                    "path": f"/{resource}/{{identifier}}",
                    "expected_json": {"identifier": "value"},
                },
            ]
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("resource", ["sessions", "orders"])
@pytest.mark.parametrize("case", ["available", "empty", "failed"])
async def test_query_data_without_domain_specific_rules(resource, case):
    suite = await build_basic_suite(
        contract(resource),
        [
            ReadBinding(
                source=f"GET /{resource}",
                target=f"GET /{resource}/{{identifier}}",
                variable="picked",
                json_path="$.items[0].identifier",
                template=f"/{resource}/{{{{picked}}}}",
            )
        ],
    )
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path == f"/{resource}":
            if case == "failed":
                return httpx.Response(500, json={"error": "database failure"})
            return httpx.Response(
                200, json={"items": [] if case == "empty" else [{"identifier": "existing-42"}]}
            )
        return httpx.Response(200, json={"identifier": "existing-42"})

    runner = HttpAcceptanceRunner(
        client_factory=lambda **kw: httpx.AsyncClient(**kw, transport=httpx.MockTransport(handler))
    )
    result = await runner.run(suite, "http://test")
    if case == "available":
        assert result.passed == 2 and result.failed == result.skipped == 0
        assert seen[-1] == ("GET", f"/{resource}/existing-42")
    elif case == "empty":
        assert (result.passed, result.failed, result.skipped) == (1, 0, 1)
        assert len(seen) == 1 and result.tests[1].skip_reason
    else:
        assert result.failed == 2 and result.skipped == 0
    assert all(method == "GET" for method, _ in seen)


@pytest.mark.asyncio
async def test_unresolved_detail_is_omitted_and_no_queries_stops():
    suite = await build_basic_suite(contract("orders"), [])
    assert len(suite.tests) == 1
    assert any("无法从只读结果确定" in w for w in suite.warnings)
    schema = ApiSchemaDocument.model_validate(
        {
            "endpoints": [
                {
                    "name": "创建",
                    "method": "POST",
                    "path": "/things",
                    "expected_status": 201,
                }
            ]
        }
    )
    with pytest.raises(ValueError, match="没有可执行"):
        await build_basic_suite(schema, [])


def test_optional_data_cannot_bypass_write_test_or_undeclared_variables():
    for method in ("GET", "POST"):
        suite = AcceptanceTestSuite.model_validate(
            {
                "id": "s",
                "tests": [
                    {
                        "id": "t",
                        "name": "invalid guard",
                        "method": method,
                        "path": "/things",
                        "expected_status": 200,
                        "category": "happy_path",
                        "skip_if_missing": ["unknown"],
                    }
                ],
            }
        )
        with pytest.raises(ValueError):
            validate_suite(suite)


def test_skipped_query_never_counts_as_pass_or_hides_failure():
    common = dict(
        audit_id="audit",
        policy={},
        comparison={"comparable": True, "baseline_audit_id": "base"},
        dispositions=[],
        api_executed=True,
        scan_status="success",
        evidence_path=None,
    )
    skipped = {"name": "detail", "passed": False, "skipped": True}
    gate = evaluate_project_gate(**common, api_results=[{"passed": True}, skipped])
    assert gate["status"] == "inconclusive"
    assert any("查询数据" in reason for reason in gate["blocking_reasons"])
    failed = evaluate_project_gate(**common, api_results=[{"passed": False}, skipped])
    assert failed["status"] == "fail"


@pytest.mark.asyncio
@pytest.mark.parametrize("braces", ["single", "double"])
@pytest.mark.parametrize("empty", [False, True])
async def test_whole_request_compilation_with_three_independent_parameters(braces, empty):
    target = "/groups/{group}/entries/{entry}/versions/{version}"
    template = "/groups/{{group}}/entries/{{entry}}/versions/{{version}}"
    if braces == "single":
        template = target
    endpoints = [
        {"name": key, "method": "GET", "path": "/" + key, "expected_json": {"items": []}}
        for key in ("groups", "entries", "versions")
    ]
    endpoints.append(
        {"name": "多参数详情", "method": "GET", "path": target, "expected_json": {"ok": True}}
    )
    suite = await build_basic_suite(
        ApiSchemaDocument.model_validate({"endpoints": endpoints}),
        [
            ReadBinding(
                source="GET /" + source,
                target="GET " + target,
                variable=name,
                json_path="$.items[0].id",
                template=template,
            )
            for source, name in (("groups", "group"), ("entries", "entry"), ("versions", "version"))
        ],
    )
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path in {"/groups", "/entries", "/versions"}:
            name = request.url.path[1:]
            return httpx.Response(
                200,
                json={"items": [] if empty and name == "versions" else [{"id": name + "-value"}]},
            )
        return httpx.Response(200, json={"ok": True})

    result = await HttpAcceptanceRunner(
        client_factory=lambda **kw: httpx.AsyncClient(**kw, transport=httpx.MockTransport(handler))
    ).run(suite, "http://test")
    assert result.failed == 0
    if empty:
        assert result.skipped == 1 and result.passed == 3 and len(paths) == 3
    else:
        assert result.passed == 4 and result.skipped == 0
        assert "/groups/groups-value/entries/entries-value/versions/versions-value" in paths


@pytest.mark.asyncio
async def test_invalid_binding_and_cycle_do_not_poison_independent_queries():
    schema = ApiSchemaDocument.model_validate(
        {
            "endpoints": [
                {"name": "健康", "method": "GET", "path": "/health"},
                {"name": "甲", "method": "GET", "path": "/a/{id}"},
                {"name": "乙", "method": "GET", "path": "/b/{id}"},
                {"name": "丙", "method": "GET", "path": "/c/{id}"},
            ]
        }
    )
    bindings = [
        ReadBinding(
            source="GET /b/{id}",
            target="GET /a/{id}",
            variable="id",
            json_path="$.id",
            template="/a/{{id}}",
        ),
        ReadBinding(
            source="GET /a/{id}",
            target="GET /b/{id}",
            variable="id",
            json_path="$.id",
            template="/b/{{id}}",
        ),
        ReadBinding(
            source="GET /health",
            target="GET /c/{id}",
            variable="id",
            json_path="$.id",
            template="/c/{{undeclared}}",
        ),
    ]
    suite = await build_basic_suite(schema, bindings)
    assert [t.path for t in suite.tests] == ["/health"]
    assert any("循环" in warning for warning in suite.warnings)
    assert any("明确的数据来源" in warning for warning in suite.warnings)
