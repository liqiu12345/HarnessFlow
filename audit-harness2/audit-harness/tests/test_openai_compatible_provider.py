import pytest

from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider


def test_loads_json_object_extracts_first_object_from_mixed_text():
    content = (
        "I'll explain briefly.\n"
        '{"endpoints": [{"path": "/health"}], "warnings": []}\n'
        "Extra explanation that should be ignored."
    )

    payload = OpenAICompatibleLlmProvider._loads_json_object(content)

    assert payload["endpoints"][0]["path"] == "/health"


def test_loads_json_object_rejects_non_object_json():
    with pytest.raises(ValueError):
        OpenAICompatibleLlmProvider._loads_json_object('[{"path": "/health"}]')


def test_extract_first_json_handles_braces_inside_strings():
    content = 'prefix {"message": "literal } brace", "ok": true} suffix'

    extracted = OpenAICompatibleLlmProvider._extract_first_json(content)

    assert extracted == '{"message": "literal } brace", "ok": true}'


@pytest.mark.parametrize(
    ("content", "reason", "expected"),
    [
        ('{"x":', "length", "finish_reason=length | content_length=5 | content_blank=False"),
        ("  ", "stop", "finish_reason=stop | content_length=2 | content_blank=True"),
        (None, None, "finish_reason=None | content_length=0 | content_blank=True"),
    ],
)
async def test_invalid_completion_logs_diagnostics(monkeypatch, caplog, content, reason, expected):
    import httpx

    from app.core.config import Settings
    from app.core.exceptions import LlmError

    async def post(self, url, **kwargs):
        choice = {"message": {"content": content}, "finish_reason": reason}
        return httpx.Response(200, json={"choices": [choice]}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    provider = OpenAICompatibleLlmProvider(Settings(llm_model="test", llm_api_key="test"))
    with pytest.raises(LlmError):
        await provider.generate_json(system_prompt="json", user_prompt="test")
    assert expected in caplog.text
