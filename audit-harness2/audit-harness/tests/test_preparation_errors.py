"""Keep the actual model-service failure visible through the local API and CLI."""

import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from app.cli.client import ApiError, HarnessHttpClient, HttpRequestError
from app.core.config import Settings
from app.core.exceptions import LlmError


@pytest.mark.parametrize(
    "body",
    [
        {"code": 40000, "msg": "模型服务暂时不可用（上游 HTTP 500）"},
        ["invalid-envelope"],
    ],
)
def test_cli_retains_structured_502_without_exposing_unknown_body(monkeypatch, tmp_path, body):
    monkeypatch.setattr("app.security.access.LocalAccess.token", lambda _: "test")

    def fail(*args, **kwargs):
        raise HTTPError(
            "http://127.0.0.1:8000/test",
            502,
            "Bad Gateway",
            {},
            io.BytesIO(json.dumps(body).encode()),
        )

    monkeypatch.setattr("app.cli.client.build_opener", lambda *a: SimpleNamespace(open=fail))
    client = HarnessHttpClient("http://127.0.0.1:8000", access_root=tmp_path)
    with pytest.raises(ApiError if isinstance(body, dict) else HttpRequestError) as caught:
        client._request("GET", "/test")
    if isinstance(body, dict):
        assert caught.value.code == 40000
        assert "上游 HTTP 500" in caught.value.msg
    else:
        assert "invalid-envelope" not in str(caught.value)


@pytest.mark.asyncio
async def test_preparation_api_explains_upstream_500_without_returning_private_detail(monkeypatch):
    from app.api.v1.routes import projects

    class ProjectService:
        def __init__(self, *args):
            pass

        async def get(self, project_id):
            return SimpleNamespace(last_path="/tmp/test-repo")

        async def verify_checkout(self, *args):
            pass

    async def fail(*args, **kwargs):
        raise LlmError("sensitive upstream details", context={"status_code": 500})

    monkeypatch.setattr(projects, "ProjectService", ProjectService)
    monkeypatch.setattr("app.services.preparation_service.PreparationService.generate", fail)
    response = await projects.prepare_project(
        "test",
        projects.PreparationRequest(kind="suite_from_project"),
        object(),
        Settings(_env_file=None),
    )
    body = json.loads(response.body)
    assert response.status_code == 502
    assert "上游 HTTP 500" in body["msg"]
    assert "项目文件未修改" in body["msg"]
    assert "sensitive" not in body["msg"]
