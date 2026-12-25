import pytest

from app.api_testing.http_acceptance_runner import HttpAcceptanceRunner
from app.api_testing.request_renderer import RequestRenderer
from app.generators.acceptance_test_generator import SchemaAcceptanceTestGenerator
from app.schemas.acceptance_test import AcceptanceTest
from app.schemas.api_schema import ApiEndpoint, ApiField, ApiSchemaDocument, FollowRead


def test_renderer_accepts_numeric_test_id():
    test = AcceptanceTest(
        id="next",
        name="get",
        method="GET",
        path="/sessions/{{07bc1439-72a7-47c3-9103-96f3152cd224.id}}",
        expected_status=200,
        category="chain",
    )
    rendered, failures = RequestRenderer().render(
        test,
        {"07bc1439-72a7-47c3-9103-96f3152cd224.id": 7},
    )
    assert failures == []
    assert rendered["path"] == "/sessions/7"
    assert "{{" not in rendered["path"]


@pytest.mark.asyncio
async def test_missing_numeric_variable_does_not_send_braces():
    test = AcceptanceTest(
        id="next",
        name="get",
        method="GET",
        path="/sessions/{{07bc1439-72a7-47c3-9103-96f3152cd224.id}}",
        expected_status=200,
        category="chain",
    )
    import httpx

    async with httpx.AsyncClient(base_url="http://testserver") as client:
        result = await HttpAcceptanceRunner()._run_one(client, test, {})
    assert result.passed is False
    assert result.status_code is None
    assert any("missing variable" in item for item in result.failures)
    assert all("{{" not in item for item in result.failures)


@pytest.mark.asyncio
async def test_document_phrases_do_not_add_follow_reads():
    schema = ApiSchemaDocument(
        endpoints=[
            ApiEndpoint(
                name="Create session",
                method="POST",
                path="/sessions",
                request_example={"title": "string"},
                request_fields=[ApiField(name="title", type="string", required=True)],
                expected_status=201,
                expected_json={"id": 1, "title": "alpha"},
                required_paths=["id", "title"],
            ),
            ApiEndpoint(
                name="Get session",
                method="GET",
                path="/sessions/{id}",
                expected_status=200,
                expected_json={"id": 1, "title": "alpha"},
                required_paths=["id", "title"],
            ),
            ApiEndpoint(
                name="Update session",
                method="PATCH",
                path="/sessions/{id}",
                request_example={"title": "string"},
                request_fields=[ApiField(name="title", type="string", required=True)],
                expected_status=200,
            ),
            ApiEndpoint(
                name="Delete session",
                method="DELETE",
                path="/sessions/{id}",
                expected_status=200,
            ),
        ]
    )
    suite = await SchemaAcceptanceTestGenerator().generate(schema)
    names = [test.name for test in suite.tests]
    assert "Create session - read after" not in names
    assert "Update session - read after" not in names
    assert "Delete session - read after" not in names
    assert all(test.poll is None and not test.expected_events for test in suite.tests)
    create = next(test for test in suite.tests if test.name.startswith("Create session"))
    update = next(test for test in suite.tests if test.name.startswith("Update session"))
    assert create.body == {"title": "alpha"}
    assert update.body == {"title": "beta"}


@pytest.mark.asyncio
async def test_empty_example_still_sends_compared_title():
    schema = ApiSchemaDocument(
        endpoints=[
            ApiEndpoint(
                name="Create session",
                method="POST",
                path="/sessions",
                request_example={},
                expected_status=201,
                expected_json={"id": 1},
                required_paths=["id"],
                follow_reads=[
                    FollowRead(path="/sessions/{id}", expected_status=200, compare_field="title")
                ],
            )
        ]
    )
    suite = await SchemaAcceptanceTestGenerator().generate(schema)
    assert suite.tests[0].body == {"title": "alpha"}
    assert suite.tests[1].assertions[0].expected == "alpha"


@pytest.mark.asyncio
async def test_real_example_is_kept():
    schema = ApiSchemaDocument(
        endpoints=[
            ApiEndpoint(
                name="Create",
                method="POST",
                path="/sessions",
                request_example={"title": "季度计划"},
                request_fields=[ApiField(name="title", type="string")],
                expected_status=201,
                expected_json={"id": 1, "title": "季度计划"},
                required_paths=["id"],
                follow_reads=[
                    FollowRead(path="/sessions/{id}", expected_status=200, compare_field="title")
                ],
            )
        ]
    )
    suite = await SchemaAcceptanceTestGenerator().generate(schema)
    assert suite.tests[0].body == {"title": "季度计划"}
    assert suite.tests[1].assertions[0].expected == "季度计划"
