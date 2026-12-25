from app.api_testing.sse_assertions import SseAssertionEngine


def _events(*chunks: str) -> str:
    return "".join(f"data: {chunk}\n\n" for chunk in chunks)


def test_content_then_done_passes() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"content","text":"hello"}', '{"type":"done"}'),
        ["content", "done"],
    )
    assert failures == []


def test_content_without_done_fails() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"content","text":"hello"}'),
        ["content", "done"],
    )
    assert failures
    assert "SSE event order" in failures[0]
    assert "content" in failures[0]


def test_done_before_content_fails() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"done"}', '{"type":"content","text":"hello"}'),
        ["content", "done"],
    )
    assert "SSE event order" in failures[0]
    assert "['done', 'content']" in failures[0]


def test_error_only_passes_when_expected() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"error","text":"failed"}'),
        ["error"],
    )
    assert failures == []


def test_error_then_done_fails_when_only_error_is_expected() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"error","text":"failed"}', '{"type":"done"}'),
        ["error"],
    )
    assert "SSE event order" in failures[0]


def test_legacy_suite_still_requires_a_done_marker() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"chunk","content":"hello"}')
    )
    assert failures == ["SSE stream did not contain a done event or [DONE] marker"]


def test_legacy_error_event_still_fails() -> None:
    _, failures = SseAssertionEngine().assert_sse(
        _events('{"type":"error","message":"Connection error."}', "[DONE]")
    )
    assert failures == ["SSE error event: Connection error."]
