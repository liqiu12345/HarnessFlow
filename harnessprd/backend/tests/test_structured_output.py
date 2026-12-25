from services.structured_output import extract_json_object, parse_structured_sync, repair_json_text


def test_extract_json_object():
    text = '前言\n```json\n{"passed": true, "summary": "ok", "issues": []}\n```\n'
    data = extract_json_object(text)
    assert data and data["passed"] is True


def test_repair_trailing_comma():
    raw = '{"passed": true, "summary": "x", "issues": [],}'
    data = repair_json_text(raw)
    assert data and data["summary"] == "x"


def test_fallback_path():
    data = parse_structured_sync("not json", fallback={"passed": False, "summary": "fallback", "issues": []})
    assert data["_parse_path"] == "fallback"
    assert data["summary"] == "fallback"
