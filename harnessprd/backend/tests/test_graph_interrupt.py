"""图内 HITL：langgraph.types.interrupt + Command(resume=...)。"""

from __future__ import annotations

import asyncio
import os

import pytest

# 单测强制 mock，避免外网
os.environ["LLM_PROVIDER_MODE"] = "mock"


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    from core.config import settings

    monkeypatch.setattr(settings, "llm_provider_mode", "mock")
    monkeypatch.setattr(settings, "hitl_enabled", True)
    monkeypatch.setattr(settings, "milvus_enabled", True)
    from services.graphs.prd_graph import reset_collaboration_graph

    reset_collaboration_graph()
    yield
    reset_collaboration_graph()


def test_interrupt_then_resume_approve():
    from services.graphs.prd_graph import (
        resume_collaboration,
        run_collaboration_until_interrupt,
    )

    async def _run():
        partial, payload, tid = await run_collaboration_until_interrupt(
            requirements_summary={
                "product_name": "Demo",
                "product_goal": "learn interrupt",
                "target_users": ["dev"],
                "mvp_features": [{"name": "HITL", "description": "graph interrupt"}],
            },
            user_id="u-test",
            session_id="s-test",
            job_id="job-interrupt-1",
            max_turns=10,
        )
        assert payload is not None, "expected graph interrupt payload"
        assert "prompt" in payload or "actions" in payload
        assert (partial.get("draft") or "").strip(), "draft should exist before HITL"
        final = await resume_collaboration(
            tid,
            {"action": "approve"},
            tool_trace=list(partial.get("tool_trace") or []),
        )
        assert final.get("cancelled") is not True
        assert (final.get("hitl_decision") or {}).get("action") == "approve"
        assert (final.get("draft") or "").strip()
        assert (final.get("degradation") or {}).get("hitl") == "langgraph_interrupt"

    asyncio.run(_run())


def test_interrupt_revise_updates_path():
    from services.graphs.prd_graph import (
        resume_collaboration,
        run_collaboration_until_interrupt,
    )

    async def _run():
        partial, payload, tid = await run_collaboration_until_interrupt(
            requirements_summary={
                "product_name": "Demo",
                "product_goal": "revise",
                "target_users": ["dev"],
                "mvp_features": [{"name": "X", "description": "Y"}],
            },
            job_id="job-interrupt-2",
            max_turns=10,
        )
        assert payload is not None
        final = await resume_collaboration(
            tid,
            {"action": "revise", "feedback": "请强调 MVP 验收口径"},
            tool_trace=list(partial.get("tool_trace") or []),
        )
        assert (final.get("hitl_decision") or {}).get("action") == "revise"
        assert (final.get("draft") or "").strip()

    asyncio.run(_run())
