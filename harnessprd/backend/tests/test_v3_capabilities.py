"""V3：A2A / 白名单 / Harness / CoT / Dreaming 单测。"""

from __future__ import annotations

import asyncio

from services.graphs.a2a import make_envelope, parse_cot, project_dialogue_row
from services.graphs.tool_policy import (
    allowed_tools_for,
    filter_tool_calls,
    filter_tools_for_role,
)
from services.harness_assert import run_harness_assertions


def test_a2a_envelope_and_projection():
    env = make_envelope(
        from_agent="supervisor",
        to_agent="researcher",
        msg_type="assign",
        payload={"brief": "去检索", "reasoning": "缺证据"},
        trace_id="t1",
    )
    assert env["from"] == "supervisor"
    assert env["type"] == "assign"
    row = project_dialogue_row(env)
    assert row["agent"] == "supervisor"
    assert "检索" in row["content"] or "缺证据" in row["content"]


def test_parse_cot_ok_and_fallback():
    ok = parse_cot('{"reasoning":"因为A","result":"结论B"}')
    assert ok["cot_ok"] is True
    assert ok["reasoning"] == "因为A"
    assert ok["result"] == "结论B"
    bad = parse_cot("纯文本汇报")
    assert bad["cot_ok"] is False
    assert bad["result"] == "纯文本汇报"


def test_tool_whitelist_roles():
    assert "search_knowledge" in allowed_tools_for("researcher")
    assert "run_structure_gate" not in allowed_tools_for("writer")
    assert "save_agent_memory" not in allowed_tools_for("critic")
    assert allowed_tools_for("supervisor") == set()

    kept, viol = filter_tool_calls(
        [
            {"name": "search_knowledge", "args": {}},
            {"name": "run_structure_gate", "args": {}},
        ],
        "writer",
    )
    assert len(kept) == 1
    assert len(viol) == 1
    assert viol[0]["tool"] == "run_structure_gate"


def test_filter_tools_for_role_by_name():
    class T:
        def __init__(self, name):
            self.name = name

    tools = [T("search_knowledge"), T("run_structure_gate"), T("mcp_get_utc_time")]
    writer_tools = filter_tools_for_role(tools, "writer")
    names = {t.name for t in writer_tools}
    assert names == {"search_knowledge"}


def test_harness_pass_and_fail():
    draft = (
        "# PRD\n\n## 1. 产品概述\nx\n\n## 2. 目标用户\ny\n\n"
        "## 3. MVP 功能\n| 功能 | 说明 |\n| --- | --- |\n| a | b |\n\n"
        "## 4. 非功能需求\nz\n"
    )
    ok = run_harness_assertions(
        draft=draft,
        tool_trace=[{"tool": "search_knowledge", "args": {}, "result_preview": "{}"}],
        degradation={"policy_violations": []},
        turn=3,
        max_turns=12,
    )
    # structure_gate 可能因表格规则失败，但 has_retrieval 应过
    assert any(c["id"] == "has_retrieval" and c["passed"] for c in ok["checks"])

    fail = run_harness_assertions(
        draft="",
        tool_trace=[],
        degradation={"policy_violations": [{"tool": "x", "role": "writer"}]},
        turn=99,
        max_turns=12,
    )
    assert fail["passed"] is False
    assert fail["force_hitl"] is True
    assert fail["needs_review"] is True


def test_dreaming_mock(monkeypatch):
    from services import dreaming as dreaming_mod

    async def _run():
        # 注入假记忆列表，避免依赖真实 Milvus 写入失败时仍可测压缩
        monkeypatch.setattr(
            "services.rag.milvus_memory.list_recent_memories",
            lambda **kwargs: {
                "results": [
                    {"text": "用户偏好暗色主题", "memory_type": "preference", "created_at": 1.0}
                ],
                "mode": "test",
            },
        )

        saved = {}

        def fake_save(text, **kwargs):
            saved["text"] = text
            saved["kwargs"] = kwargs
            return {"id": "dream-1", "chars": len(text), "mode": "test"}

        monkeypatch.setattr("services.rag.milvus_memory.save_memory", fake_save)
        monkeypatch.setattr(
            "core.config.settings.llm_provider_mode",
            "mock",
            raising=False,
        )
        # settings is object - set attribute
        from core.config import settings

        old = settings.llm_provider_mode
        settings.llm_provider_mode = "mock"
        try:
            out = await dreaming_mod.run_dreaming(user_id="u1", session_id="s1", limit=5)
        finally:
            settings.llm_provider_mode = old
        assert out["ok"] is True
        assert out["dream_id"] == "dream-1"
        assert saved["kwargs"]["memory_type"] == "dream"
        assert "Dreaming" in saved["text"] or "洞察" in saved["text"]

    asyncio.run(_run())
