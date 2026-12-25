import pytest

from app.code_review.context_review import review_change_async
from app.core.config import Settings
from app.core.exceptions import LlmError
from app.schemas.audit import AuditCreateRequest


class ScriptedLlm:
    def __init__(self, conclusion: dict | None = None, fail: bool = False):
        self.conclusion = conclusion or {"findings": [], "test_suggestions": []}
        self.fail = fail
        self.calls = 0
        self.prompts: list[str] = []

    async def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict:
        self.calls += 1
        self.prompts.append(user_prompt)
        if self.fail:
            raise LlmError("LLM returned invalid JSON")
        return self.conclusion


def _request(patch: str) -> AuditCreateRequest:
    return AuditCreateRequest(
        requester_id="review-test",
        repo=".",
        audit_mode="change",
        base_commit="abc",
        patch=patch,
        llm_policy="mock",
        api_document_markdown="eval",
        startup_command="python app.py",
        service_port=8000,
    )


@pytest.mark.asyncio
async def test_one_call_attaches_the_changed_function(tmp_path):
    workspace = tmp_path / "repo"
    app = workspace / "app"
    app.mkdir(parents=True)
    (app / "service.py").write_text(
        "def fetch(url):\n    return url\n",
        encoding="utf-8",
    )
    patch = (
        "diff --git a/app/service.py b/app/service.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-    return url\n"
        "+    return url\n"
    )
    llm = ScriptedLlm()
    meta, findings, _ = await review_change_async(
        workspace=workspace,
        request=_request(patch),
        settings=Settings(llm_api_key="k", llm_model="m"),
        llm=llm,
    )
    assert llm.calls == 1
    assert meta.calls == 1
    assert "def fetch(url):" in llm.prompts[0]
    assert findings == []
    assert meta.files == ["app/service.py"]


@pytest.mark.asyncio
async def test_missing_citation_is_dropped(tmp_path):
    workspace = tmp_path / "repo"
    app = workspace / "app"
    app.mkdir(parents=True)
    (app / "service.py").write_text("def fetch(url):\n    return url\n", encoding="utf-8")
    patch = "diff --git a/app/service.py b/app/service.py\n@@ -1,2 +1,2 @@\n-    return url\n+    return url\n"
    llm = ScriptedLlm(
        {
            "findings": [
                {
                    "severity": "high",
                    "category": "patch_review",
                    "file": "missing.py",
                    "line": 1,
                    "message": "外部输入可以执行",
                    "suggestion": "check",
                    "evidence": "eval(bar)",
                },
                {
                    "severity": "high",
                    "category": "patch_review",
                    "file": "app/service.py",
                    "line": 2,
                    "message": "返回值变了",
                    "suggestion": "check",
                    "evidence": "return missing",
                },
            ]
        }
    )
    meta, findings, _ = await review_change_async(
        workspace=workspace,
        request=_request(patch),
        settings=Settings(llm_api_key="k", llm_model="m"),
        llm=llm,
    )
    assert findings == []
    assert [item["reason"] for item in meta.dropped] == ["编造来源", "编造来源"]


@pytest.mark.asyncio
async def test_citation_on_the_line_is_kept(tmp_path):
    workspace = tmp_path / "repo"
    app = workspace / "app"
    app.mkdir(parents=True)
    (app / "service.py").write_text("def fetch(url):\n    return url\n", encoding="utf-8")
    patch = "diff --git a/app/service.py b/app/service.py\n@@ -1,2 +1,2 @@\n+    return url\n"
    llm = ScriptedLlm(
        {
            "findings": [
                {
                    "severity": "medium",
                    "category": "patch_review",
                    "file": "app/service.py",
                    "line": 2,
                    "message": "直接返回了参数",
                    "suggestion": "check",
                    "evidence": "return url",
                }
            ]
        }
    )
    _, findings, _ = await review_change_async(
        workspace=workspace,
        request=_request(patch),
        settings=Settings(llm_api_key="k", llm_model="m"),
        llm=llm,
    )
    assert findings[0].evidence == "return url"
    assert findings[0].review_level == "evidence"


@pytest.mark.asyncio
async def test_invalid_json_is_a_failure(tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    llm = ScriptedLlm(fail=True)
    meta, findings, _ = await review_change_async(
        workspace=workspace,
        request=_request("diff --git a/a.py b/a.py\n+x = 1\n"),
        settings=Settings(llm_api_key="k", llm_model="m"),
        llm=llm,
    )
    assert findings == []
    assert meta.calls == 1
    assert "invalid JSON" in (meta.warning or "")
