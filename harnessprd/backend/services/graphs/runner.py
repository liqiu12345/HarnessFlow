"""
Graph 运行入口：把「协作图」接到 Job / WebSocket / 人审端口。

职责边界：
- job_runner.py：任务生命期、飞行 Semaphore、落库、取消
- 本文件：PRD 走 V3 协作图；API Docs/Prompts 仍走 DocumentService + RAG/HITL
- prd_graph.py：纯图逻辑（不关心套接字）

读法：先看 run_prd_graph_events（或同等导出）如何
  ainvoke → 推 agent_message/a2a/tool → interrupt 等人审 → resume → harness 断言。
"""

from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Dict, List, Optional

from core.config import settings
from services.document_service import DocumentService
from services.ports import human_gate, job_events  # 事件端口 / 人审端口（可 Fake 测）
from services.quality_gate import run_quality_gate
from services.rag.citations import detect_unsupported_claims
from services.rag.retriever import search_with_citations
from services.redis_snapshot import redis_status, save_job_snapshot

logger = logging.getLogger(__name__)
_document_service = DocumentService()  # 非 PRD 产物仍走旧编排


def _summary_query(summary: Dict[str, Any]) -> str:
    """从结构化摘要拼检索 query（产品名/目标/用户/MVP）。"""
    parts = [
        summary.get("product_name") or "",
        summary.get("product_goal") or "",
        " ".join(summary.get("target_users") or []),
    ]
    for feat in summary.get("mvp_features") or []:
        if isinstance(feat, dict):
            parts.append(feat.get("name") or "")
            parts.append(feat.get("description") or "")
    return " ".join(p for p in parts if p)


def _format_conversation(messages: Optional[List[Dict[str, str]]]) -> str:
    """澄清消息列表 → 纯文本上下文，注入图的 conversation_context。"""
    if not messages:
        return ""
    lines = []
    for m in messages:
        role = m.get("role") or "user"
        content = m.get("content") or ""
        if content:
            lines.append(f"{role}: {content}")
    return "\n".join(lines)


def _emit_collab_progress(
    state: Dict[str, Any],
    *,
    job_id: Optional[str],
    seen_dialogue: int,
    seen_tools: int,
    seen_a2a: int = 0,
) -> tuple[list, int, int, int]:
    """
    把「尚未推送」的 dialogue / tool_trace / A2A 转成 WS 事件。
    seen_* 游标避免 interrupt 前后重复广播。
    """
    events: list = []
    dialogue = state.get("agent_dialogue") or []
    for row in dialogue[seen_dialogue:]:
        ev: Dict[str, Any] = {
            "type": "agent_message",
            "agent": row.get("agent") or "agent",
            "content": row.get("content") or "",
        }
        if row.get("reasoning"):
            ev["reasoning"] = row.get("reasoning")
        if row.get("a2a_type"):
            ev["a2a_type"] = row.get("a2a_type")
        if row.get("trace_id"):
            ev["trace_id"] = row.get("trace_id")
        events.append(ev)
    tools = state.get("tool_trace") or []
    for t in tools[seen_tools:]:
        events.append(
            {
                "type": "tool_call",
                "tool": t.get("tool"),
                "args": t.get("args"),
                "result_preview": t.get("result_preview"),
            }
        )
    inbox = state.get("a2a_inbox") or []
    for env in inbox[seen_a2a:]:
        payload = env.get("payload") or {}
        events.append(
            {
                "type": "a2a",
                "from": env.get("from"),
                "to": env.get("to"),
                "a2a_type": env.get("type"),
                "trace_id": env.get("trace_id"),
                "reasoning": (payload.get("reasoning") or "")[:400],
                "result_preview": str(
                    payload.get("result") or payload.get("brief") or ""
                )[:500],
            }
        )
    if job_id and dialogue:
        save_job_snapshot(
            job_id,
            {
                "artifact": "prd",
                "phase": "collaborate",
                "draft": (state.get("draft") or "")[-2000:],
            },
        )
    return events, len(dialogue), len(tools), len(inbox)


async def _run_prd_stategraph(
    payload: Dict[str, Any],
    *,
    job_id: Optional[str],
    user_id: Optional[str],
) -> AsyncIterator[Dict[str, Any]]:
    """
    PRD 主路径：StateGraph 多 Agent + 图内 interrupt HITL。
    JobRunner 只消费本生成器 yield 的事件，不直接碰套接字。
    """
    from services.graphs.prd_graph import (
        resume_collaboration,  # Command(resume=...)
        run_collaboration_until_interrupt,  # 跑到 interrupt 或结束
    )
    from services.rag.milvus_memory import milvus_memory_status

    # 降级与编排元信息，最终写入 done.degradation
    degradation: Dict[str, Any] = {
        "redis": redis_status(),
        "llm": settings.llm_provider_mode,
        "graph": "langgraph_stategraph_multi_agent_v3",
        "hitl": "langgraph_interrupt",
        "milvus_memory": milvus_memory_status(),
        "v3": [
            "supervisor_worker",
            "tool_whitelist",
            "a2a",
            "cot",
            "harness_assert",
            "mcp_client",
        ],
    }
    yield {"type": "phase", "phase": "collaborate_started"}
    yield {
        "type": "agent_message",
        "agent": "system",
        "content": "启动 V3：Supervisor-Worker + A2A/CoT/白名单；HITL 图内 interrupt",
    }

    summary = payload.get("requirements_summary") or {}
    conv = _format_conversation(payload.get("conversation_messages"))
    seen_d = 0
    seen_t = 0
    seen_a = 0

    try:
        partial, hitl_payload, thread_id = await run_collaboration_until_interrupt(
            requirements_summary=summary,
            conversation_context=conv,
            user_id=user_id or "system",
            session_id=str(payload.get("session_id") or ""),
            job_id=job_id or "",
            max_turns=12,
            thread_id=job_id or None,
        )
    except Exception as exc:
        logger.exception("StateGraph collaboration failed")
        yield {"type": "error", "message": f"多 Agent 协作失败: {exc}"}
        return

    events, seen_d, seen_t, seen_a = _emit_collab_progress(
        partial,
        job_id=job_id,
        seen_dialogue=seen_d,
        seen_tools=seen_t,
        seen_a2a=seen_a,
    )
    for ev in events:
        yield ev

    draft = (partial.get("draft") or "").strip()
    review = partial.get("review")
    citations = list(partial.get("citations") or [])
    degradation.update(partial.get("degradation") or {})

    # 兼容前端：把草稿拆成 text_delta 流
    if draft:
        yield {"type": "phase", "phase": "writer_started"}
        chunk = 120
        for i in range(0, len(draft), chunk):
            yield {"type": "text_delta", "phase": "writer", "content": draft[i : i + chunk]}
    if review:
        yield {"type": "phase", "phase": "review_started"}
        yield {"type": "review", "phase": "review", "content": review}
    yield {"type": "retrieve", "citations": citations, "degradation": degradation}

    final = partial
    # ---------- 图内 interrupt 桥接：端口等人审 → resume ----------
    if hitl_payload is not None and job_id:
        request = {
            "type": "hitl_request",
            **hitl_payload,  # prompt/actions/draft_preview/review
            "agent_dialogue": partial.get("agent_dialogue") or [],
            "tool_trace": partial.get("tool_trace") or [],
        }
        if "actions" not in request:
            request["actions"] = ["approve", "revise", "cancel"]
        await job_events.publish(job_id, request)  # 推给已连接 WS
        yield request  # JobRunner 再转一层
        # Future 硬等待：不堵事件循环；超时由端口返回 action=timeout
        decision = await human_gate.request_decision(
            job_id,
            request,
            timeout=float(settings.hitl_timeout_seconds),
        )
        yield {"type": "hitl_decision", "decision": decision}
        try:
            # 同一 thread_id 上 Command(resume=decision) 恢复图
            final = await resume_collaboration(
                thread_id,
                decision or {"action": "approve"},
                tool_trace=list(partial.get("tool_trace") or []),
            )
        except Exception as exc:
            logger.exception("resume after interrupt failed")
            yield {"type": "error", "message": f"HITL resume 失败: {exc}"}
            return
        more, seen_d, seen_t, seen_a = _emit_collab_progress(
            final,
            job_id=job_id,
            seen_dialogue=seen_d,
            seen_tools=seen_t,
            seen_a2a=seen_a,
        )
        for ev in more:
            yield ev
        new_draft = (final.get("draft") or "").strip()
        if new_draft and new_draft != draft:
            yield {"type": "phase", "phase": "rewrite_started"}
            for i in range(0, len(new_draft), 120):
                yield {
                    "type": "text_delta",
                    "phase": "rewrite",
                    "content": new_draft[i : i + 120],
                }
            draft = new_draft
        degradation.update(final.get("degradation") or {})
        citations = list(final.get("citations") or citations)

    if final.get("cancelled"):
        yield {"type": "error", "message": "用户在 HITL 取消了任务", "code": "HITL_CANCEL"}
        return

    draft = (final.get("draft") or draft or "").strip()
    review = final.get("review") or review
    if not draft:
        yield {"type": "error", "message": "协作结束但未产出 PRD 草稿"}
        return

    degradation["tool_calls"] = len(final.get("tool_trace") or [])
    degradation["agent_turns"] = len(final.get("agent_dialogue") or [])
    degradation["a2a_count"] = len(final.get("a2a_inbox") or [])

    from services.harness_assert import run_harness_assertions

    harness = run_harness_assertions(
        draft=draft,
        tool_trace=list(final.get("tool_trace") or []),
        degradation=degradation,
        hitl_decision=final.get("hitl_decision"),
        turn=int(final.get("turn") or 0),
        max_turns=int(final.get("max_turns") or 12),
        doc_type="prd",
    )
    gate = harness.get("quality_gate") or run_quality_gate("prd", draft, {})
    unsupported = detect_unsupported_claims(draft, citations)

    # Harness 高严重度失败：图内未进人审时强制 HITL；已人审则标记 needs_review
    first_hitl_ran = hitl_payload is not None
    if (
        harness.get("force_hitl")
        and job_id
        and settings.hitl_enabled
        and not first_hitl_ran
    ):
        yield {
            "type": "harness",
            "harness": harness,
            "content": "Harness 断言未通过，进入强制人审",
        }
        request = {
            "type": "hitl_request",
            "prompt": "Harness 断言未通过，请复核后决定：通过 / 修订 / 取消",
            "actions": ["approve", "revise", "cancel"],
            "draft_preview": draft[:1500],
            "review": review,
            "harness": harness,
        }
        await job_events.publish(job_id, request)
        yield request
        decision = await human_gate.request_decision(
            job_id,
            request,
            timeout=float(settings.hitl_timeout_seconds),
        )
        yield {"type": "hitl_decision", "decision": decision, "reason": "harness_force"}
        if (decision or {}).get("action") == "cancel":
            yield {
                "type": "error",
                "message": "用户在 Harness 强制人审中取消",
                "code": "HITL_CANCEL",
            }
            return
        if (decision or {}).get("action") == "revise":
            harness = {**harness, "needs_review": True, "human_chose_revise": True}
    elif harness.get("force_hitl"):
        harness = {**harness, "needs_review": True}

    yield {"type": "harness", "harness": harness}
    yield {
        "type": "done",
        "final_prd": draft,
        "review": review,
        "quality_gate": gate,
        "harness": harness,
        "citations": citations,
        "unsupported_claims": unsupported,
        "degradation": degradation,
        "agent_dialogue": final.get("agent_dialogue") or [],
        "a2a_inbox": final.get("a2a_inbox") or [],
        "tool_trace": final.get("tool_trace") or [],
        "hitl_decision": final.get("hitl_decision"),
        "graph": "langgraph_stategraph_multi_agent_v3",
        "needs_review": bool(harness.get("needs_review")),
    }


async def run_artifact_graph(
    artifact: str,
    payload: Dict[str, Any],
    *,
    job_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> AsyncIterator[Dict[str, Any]]:
    """产出事件：phase / agent_message / tool_call / text_delta / review / hitl_* / done。"""
    if artifact == "prd":
        async for ev in _run_prd_stategraph(payload, job_id=job_id, user_id=user_id):
            yield ev
        return

    degradation: Dict[str, Any] = {
        "redis": redis_status(),
        "llm": settings.llm_provider_mode,
        "graph": "document_service_legacy",
    }
    citations: list = []
    context_block = ""

    yield {"type": "phase", "phase": "retrieve_started"}
    try:
        query = (payload.get("prd_content") or payload.get("current_content") or "")[:2000]
        retrieved = search_with_citations(query, user_id=user_id)
        citations = retrieved.get("citations") or []
        context_block = retrieved.get("context_block") or ""
        degradation.update(retrieved.get("degradation") or {})
        yield {"type": "retrieve", "citations": citations, "degradation": degradation}
    except Exception as exc:
        logger.warning("retrieve failed, continue without RAG: %s", exc)
        degradation["rag_failed"] = str(exc)

    enriched = dict(payload)
    if context_block and not artifact.startswith("optimize-"):
        enriched["prd_content"] = (enriched.get("prd_content") or "") + "\n\n" + context_block

    if artifact == "api-docs":
        stream = _document_service.generate_api_docs_stream(
            enriched["prd_content"],
            enriched.get("conversation_messages") or [],
        )
    elif artifact == "prompts":
        stream = _document_service.generate_prompts_stream(
            enriched["prd_content"],
            enriched.get("api_docs_content") or "",
        )
    elif artifact.startswith("optimize-"):
        stream = _document_service.optimize_document_stream(
            enriched["doc_type"],
            enriched["current_content"],
            enriched["instruction"],
            enriched.get("context") or "",
        )
    else:
        yield {"type": "error", "message": f"Unsupported artifact: {artifact}"}
        return

    final_event: Optional[Dict[str, Any]] = None
    draft = ""
    review = None
    async for event in stream:
        et = event.get("type")
        if et in ("chunk", "text_delta"):
            draft += event.get("content") or ""
        if et == "review":
            review = event.get("content")
        if et == "done":
            final_event = event
            draft = event.get("content") or draft
            review = event.get("review") or review
        if job_id and et in ("text_delta", "phase", "review"):
            save_job_snapshot(
                job_id,
                {"artifact": artifact, "draft": draft[-2000:], "phase": event.get("phase")},
            )
        yield event

    doc_type = {
        "api-docs": "api-docs",
        "prompts": "prompts",
        "optimize-prd": "prd",
        "optimize-api-docs": "api-docs",
        "optimize-prompts": "prompts",
    }.get(artifact, "prd")
    gate = run_quality_gate(doc_type, draft, {})
    unsupported = detect_unsupported_claims(draft, citations)
    done = dict(final_event or {"type": "done"})
    done["type"] = "done"
    done["content"] = draft
    done["review"] = review
    done["quality_gate"] = gate
    done["citations"] = citations
    done["unsupported_claims"] = unsupported
    done["degradation"] = degradation
    yield done
