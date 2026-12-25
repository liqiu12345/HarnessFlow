"""
真·LangGraph StateGraph 多 Agent 协作图（V3 核心）。

阅读地图（建议对照 源码阅读顺序.md「V3 日」）：
1. build_prd_graph() 注册节点与边
2. supervisor_node 只路由（规则兜底 + 模型选 next/brief）
3. researcher / writer / critic 按白名单 bind_tools，终回合 CoT JSON
4. tools 节点（ToolNode）执行工具后回到对应 Worker
5. human_gate_node 图内 interrupt，等人审 approve/revise/cancel
6. run_prd_collaboration / resume 由 graphs/runner.py 桥接 Job + WebSocket

关键不变量：
- Supervisor 不写长文、不调工具；Worker 不抢路由
- 越权 tool_calls 在节点内二次过滤，记入 policy_violations
- turn_budget 耗尽强制 FINISH，防止互相踢皮球
- 检查点默认 AsyncSqliteSaver（进程重启后人审可 resume）；可回退 MemorySaver
"""

from __future__ import annotations

import json  # 摘要 / 审查 / CoT 序列化
import logging
import re  # 从模型杂讯中抠 JSON
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.checkpoint.memory import MemorySaver  # 进程内检查点（非 Redis）
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode  # 执行 AIMessage.tool_calls
from langgraph.types import Command, interrupt  # 图内 HITL 暂停 / 恢复

from services.graphs.a2a import (
    append_a2a,
    append_dialogue_from_a2a,
    make_envelope,
    parse_cot,
)
from services.graphs.lc_tools import build_agent_tools, set_tool_context
from services.graphs.state import GraphState
from services.graphs.tool_policy import (
    filter_tool_calls,
    filter_tools_for_role,
    record_violations,
)
from services.llm_factory import get_llm

logger = logging.getLogger(__name__)


def _msg_text(m: BaseMessage) -> str:
    """把 LangChain message.content（str 或 block 列表）压成纯文本。"""
    c = getattr(m, "content", "") or ""
    if isinstance(c, list):
        parts = []
        for p in c:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(p.get("text") or "")
            else:
                parts.append(str(p))
        return "".join(parts)
    return str(c)


def _summary_blob(state: GraphState) -> str:
    """给 Worker 的事实源：结构化摘要 + 可选澄清上下文（聊天本身不是真相）。"""
    summary = state.get("requirements_summary") or {}
    ctx = state.get("conversation_context") or ""
    return (
        "结构化需求摘要：\n"
        + json.dumps(summary, ensure_ascii=False, indent=2)
        + ("\n\n澄清对话补充：\n" + ctx if ctx else "")
    )


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    """Supervisor 路由 JSON 解析：整段 loads 失败则正则抠第一个 {...}。"""
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _bind_llm(tools: list, temperature: float = 0.2):
    """按角色已裁剪的工具列表 bind；无 bind_tools 的 mock 模型原样返回。"""
    llm = get_llm(temperature=temperature)
    if hasattr(llm, "bind_tools"):
        return llm.bind_tools(tools)
    return llm


def _name_aimessage(msg: AIMessage, name: str) -> AIMessage:
    """给消息打上 agent 名，便于 trace / 前端区分 Supervisor vs Worker。"""
    msg.name = name
    return msg


def _trace_id(state: GraphState) -> str:
    """A2A 信封共用的协作追踪 id（优先 job 级）。"""
    return str(state.get("trace_id") or state.get("job_id") or "trace")


def _strip_unauthorized_tool_calls(
    resp: AIMessage, role: str, state: GraphState
) -> Tuple[AIMessage, Dict[str, Any]]:
    """
    白名单第二道闸：模型仍可能发出越权 tool_calls。
    裁剪后写回新 AIMessage，违规进 degradation.policy_violations。
    """
    tcs = getattr(resp, "tool_calls", None) or []
    kept, violations = filter_tool_calls(tcs, role)
    deg = record_violations(state.get("degradation"), violations)
    if violations and hasattr(resp, "tool_calls"):
        resp = AIMessage(
            content=resp.content,
            tool_calls=kept,  # 只保留合法调用，避免 ToolNode 真执行越权
            id=getattr(resp, "id", None),
            name=getattr(resp, "name", None) or role,
        )
    return resp, {"degradation": deg}


def _tool_call_id(tc: Any) -> str:
    if isinstance(tc, dict):
        return str(tc.get("id") or "")
    return str(getattr(tc, "id", "") or "")


def _sanitize_messages_for_llm(messages: List[BaseMessage]) -> List[BaseMessage]:
    """
    DeepSeek/OpenAI 要求：role=tool 必须紧跟带 tool_calls 的 assistant。
    对 messages[-N:] 截断常会切出孤儿 ToolMessage，触发 400 invalid_request_error。
    """
    out: List[BaseMessage] = []
    pending_ids: set[str] = set()
    for m in messages or []:
        if isinstance(m, ToolMessage):
            tid = str(getattr(m, "tool_call_id", "") or "")
            if tid and tid in pending_ids:
                out.append(m)
                pending_ids.discard(tid)
            continue
        if isinstance(m, AIMessage):
            # 未完成的 tool 回合被新 AI 打断：丢弃 pending，保留本条
            pending_ids = set()
            tcs = getattr(m, "tool_calls", None) or []
            out.append(m)
            for tc in tcs:
                cid = _tool_call_id(tc)
                if cid:
                    pending_ids.add(cid)
            continue
        pending_ids = set()
        out.append(m)
    # 末尾若仍有未应答 tool_calls，去掉 tool_calls 再送给模型（避免半截回合）
    if pending_ids and out and isinstance(out[-1], AIMessage):
        last = out[-1]
        out[-1] = AIMessage(
            content=last.content,
            id=getattr(last, "id", None),
            name=getattr(last, "name", None),
        )
    return out


def _recent_history(state: GraphState, limit: int) -> List[BaseMessage]:
    raw = list(state.get("messages") or [])[-limit:]
    return _sanitize_messages_for_llm(raw)


def _interrupt_payload(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """从 LangGraph ainvoke 结果里取出 __interrupt__ 载荷，供 WS 推人审卡片。"""
    items = result.get("__interrupt__") if isinstance(result, dict) else None
    if not items:
        return None
    first = items[0]
    value = getattr(first, "value", first)
    return value if isinstance(value, dict) else {"raw": value}


# ---------- 节点 ----------


async def supervisor_node(state: GraphState) -> Dict[str, Any]:
    """
    Supervisor：只决策 next + brief，不 bind 工具、不写 PRD。

    策略 = 规则兜底（保证 research→write→critic 闭环）+ 模型在合法集合内选 next。
    每调度一次 turn+1、turn_budget-1；预算耗尽直接 FINISH 进人审门。
    """
    turn = int(state.get("turn") or 0)
    max_turns = int(state.get("max_turns") or 12)
    budget = int(state.get("turn_budget") if state.get("turn_budget") is not None else max_turns)
    # ---- 硬刹车：防止无限协作烧 Token ----
    if turn >= max_turns or budget <= 0:
        env = make_envelope(
            from_agent="supervisor",
            to_agent="human_gate",
            msg_type="route",
            payload={"brief": "turn_budget_exhausted", "next": "FINISH"},
            trace_id=_trace_id(state),
        )
        return {
            "next_speaker": "FINISH",
            "done": True,
            "turn": turn,
            "turn_budget": 0,
            "worker_role": "supervisor",
            "a2a_inbox": append_a2a(state, env),
            "agent_dialogue": append_dialogue_from_a2a(state, env),
            "messages": [_name_aimessage(AIMessage(content="[supervisor] FINISH budget"), "supervisor")],
        }

    draft = (state.get("draft") or "").strip()
    review = state.get("review")
    dialogue = state.get("agent_dialogue") or []

    # ---- 规则兜底：最少走完「研→写→评」；未通过则打回写手 ----
    forced: Optional[str] = None
    if not any(d.get("agent") == "researcher" for d in dialogue):
        forced = "researcher"
    elif not draft:
        forced = "writer"
    elif review is None:
        forced = "critic"
    elif isinstance(review, dict) and not review.get("passed", True) and turn < max_turns - 1:
        forced = "writer"

    llm = get_llm(temperature=0)  # 路由宜稳，低温
    sys = SystemMessage(
        content=(
            "你是 Supervisor（只负责路由，禁止调用工具，禁止写 PRD 正文）。"
            "决定下一位 Worker，只输出 JSON："
            '{"next":"researcher|writer|critic|FINISH","reason":"...","brief":"给 Worker 的一句话任务"}。'
            "规则：缺证据→researcher；无草稿→writer；有草稿未审→critic；审查未过→writer；满意→FINISH。"
        )
    )
    human = HumanMessage(
        content=(
            f"预算剩余={budget}；草稿长度={len(draft)}；审查={json.dumps(review, ensure_ascii=False) if review else None}\n"
            f"对话摘要：\n"
            + "\n".join(
                f"- [{d.get('agent')}] {(d.get('content') or '')[:200]}" for d in dialogue[-8:]
            )
        )
    )
    next_speaker = forced or "writer"
    reason = "fallback"
    brief = f"请执行 {next_speaker}"
    try:
        resp = await llm.ainvoke([sys, human])
        parsed = _extract_json(_msg_text(resp)) or {}
        cand = str(parsed.get("next") or "").strip()
        if cand in ("researcher", "writer", "critic", "FINISH"):
            # 首轮强制研究：模型想跳过也拦回 researcher
            if forced == "researcher" and cand != "researcher":
                next_speaker = "researcher"
                reason = f"force_research_before:{cand}"
            else:
                next_speaker = cand
                reason = str(parsed.get("reason") or "")
            brief = str(parsed.get("brief") or reason or brief)
        elif forced:
            next_speaker = forced
            reason = "rule_force"
            brief = f"规则强制：{forced}"
    except Exception as exc:
        logger.warning("supervisor llm failed: %s", exc)
        next_speaker = forced or "FINISH"
        reason = f"error:{exc}"
        brief = reason

    # 发给 Worker 的 assign（或结束时的 route）
    env = make_envelope(
        from_agent="supervisor",
        to_agent=next_speaker if next_speaker != "FINISH" else "human_gate",
        msg_type="assign" if next_speaker != "FINISH" else "route",
        payload={"brief": brief, "next": next_speaker, "reason": reason},
        trace_id=_trace_id(state),
    )
    note = f"[supervisor] next={next_speaker}; reason={reason}"
    return {
        "next_speaker": next_speaker,
        "turn": turn + 1,
        "turn_budget": max(0, budget - 1),
        "done": next_speaker == "FINISH",
        "worker_role": "supervisor",
        "a2a_inbox": append_a2a(state, env),
        "agent_dialogue": append_dialogue_from_a2a(state, env),
        "messages": [_name_aimessage(AIMessage(content=note), "supervisor")],
    }


def _latest_assign_brief(state: GraphState, worker: str) -> str:
    """从 A2A inbox 倒序找发给该 Worker 的最近一条 assign.brief。"""
    for env in reversed(state.get("a2a_inbox") or []):
        if env.get("type") == "assign" and env.get("to") == worker:
            return str((env.get("payload") or {}).get("brief") or "")
    return ""


async def researcher_node(state: GraphState) -> Dict[str, Any]:
    """Researcher：检索 + 记忆 + 有限 MCP；终回合 report 信封（CoT JSON）。"""
    role = "researcher"
    all_tools = build_agent_tools()
    tools = filter_tools_for_role(all_tools, role)
    llm = _bind_llm(tools, temperature=0.2)
    brief = _latest_assign_brief(state, role)
    sys = SystemMessage(
        content=(
            "你是 Researcher Worker。只能使用已绑定工具，禁止越权。"
            "至少 search_knowledge；可 search_agent_memory / save_agent_memory / mcp_*。"
            "工具回合可只发 tool_calls。"
            "最终汇报必须输出 JSON："
            '{"reasoning":"简短推理","result":"证据要点与引用线索（中文）"}。'
            "禁止自行决定下一个 Agent（由 Supervisor 路由）。"
        )
    )
    msgs: List[BaseMessage] = [
        sys,
        HumanMessage(content=_summary_blob(state) + (f"\n\nSupervisor 任务：{brief}" if brief else "")),
    ]
    msgs.extend(_recent_history(state, 12))
    resp = await llm.ainvoke(msgs)
    if isinstance(resp, AIMessage):
        resp = _name_aimessage(resp, role)
        resp, pol = _strip_unauthorized_tool_calls(resp, role, state)
    else:
        pol = {}
    text = _msg_text(resp)
    tool_calls = getattr(resp, "tool_calls", None) or []
    updates: Dict[str, Any] = {
        "messages": [resp],
        "worker_role": role,
        **pol,
    }
    if not tool_calls:
        cot = parse_cot(text)
        env = make_envelope(
            from_agent=role,
            to_agent="supervisor",
            msg_type="report",
            payload={"reasoning": cot.get("reasoning"), "result": cot.get("result") or text},
            trace_id=_trace_id(state),
        )
        updates["a2a_inbox"] = append_a2a(state, env)
        updates["agent_dialogue"] = append_dialogue_from_a2a(state, env)
        if not cot.get("cot_ok"):
            deg = dict(updates.get("degradation") or state.get("degradation") or {})
            deg["cot_degraded"] = True
            updates["degradation"] = deg
    else:
        env = make_envelope(
            from_agent=role,
            to_agent="tools",
            msg_type="report",
            payload={"reasoning": "tool_calls", "result": "(pending tools)"},
            trace_id=_trace_id(state),
        )
        updates["a2a_inbox"] = append_a2a(state, env)
        updates["agent_dialogue"] = append_dialogue_from_a2a(state, env)
    return updates


async def writer_node(state: GraphState) -> Dict[str, Any]:
    """Writer：产出/修订 PRD 草稿；人审 revise 或 Critic 未过时带反馈重写。"""
    role = "writer"
    tools = filter_tools_for_role(build_agent_tools(), role)
    llm = _bind_llm(tools, temperature=0.3)
    review = state.get("review")
    hitl = state.get("hitl_decision") or {}
    brief = _latest_assign_brief(state, role)
    rewrite_hint = ""
    if hitl.get("action") == "revise":
        feedback = hitl.get("feedback") or "请按人审意见修订"
        rewrite_hint = f"\n【人审修订】{feedback}\n当前草稿：\n" + (state.get("draft") or "")[:6000]
    elif isinstance(review, dict) and not review.get("passed", True):
        rewrite_hint = (
            "\n审查未通过，请按意见修订全文：\n"
            + json.dumps(review, ensure_ascii=False)
            + "\n当前草稿：\n"
            + (state.get("draft") or "")[:6000]
        )
    sys = SystemMessage(
        content=(
            "你是 Writer Worker。只能用已绑定工具（检索类），禁止 save_agent_memory / run_structure_gate。"
            "需要证据时可 search_knowledge / search_agent_memory。"
            "工具回合可只发 tool_calls。"
            "最终回合输出 JSON："
            '{"reasoning":"结构与取舍说明","result":"完整 PRD Markdown 正文"}。'
            "result 必须是完整可交付 PRD，不要只写提纲。"
            "禁止自行路由下一 Agent。"
        )
    )
    msgs: List[BaseMessage] = [
        sys,
        HumanMessage(
            content=_summary_blob(state)
            + rewrite_hint
            + (f"\n\nSupervisor 任务：{brief}" if brief else "")
        ),
    ]
    msgs.extend(_recent_history(state, 16))
    resp = await llm.ainvoke(msgs)
    if isinstance(resp, AIMessage):
        resp = _name_aimessage(resp, role)
        resp, pol = _strip_unauthorized_tool_calls(resp, role, state)
    else:
        pol = {}
    text = _msg_text(resp)
    updates: Dict[str, Any] = {"messages": [resp], "worker_role": role, **pol}
    tool_calls = getattr(resp, "tool_calls", None) or []
    if not tool_calls and text.strip():
        cot = parse_cot(text)
        body = (cot.get("result") or text).strip()
        # 若 result 仍是 JSON 壳，尽量用原文
        if body.startswith("{") and "reasoning" in body and len(body) < 200:
            body = text.strip()
        updates["draft"] = body
        env = make_envelope(
            from_agent=role,
            to_agent="supervisor",
            msg_type="report",
            payload={"reasoning": cot.get("reasoning"), "result": body[:3000]},
            trace_id=_trace_id(state),
        )
        updates["a2a_inbox"] = append_a2a(state, env)
        updates["agent_dialogue"] = append_dialogue_from_a2a(state, env)
        if not cot.get("cot_ok"):
            deg = dict(updates.get("degradation") or state.get("degradation") or {})
            deg["cot_degraded"] = True
            updates["degradation"] = deg
    else:
        env = make_envelope(
            from_agent=role,
            to_agent="tools",
            msg_type="report",
            payload={"reasoning": "tool_calls", "result": "(pending tools)"},
            trace_id=_trace_id(state),
        )
        updates["a2a_inbox"] = append_a2a(state, env)
        updates["agent_dialogue"] = append_dialogue_from_a2a(state, env)
    return updates


async def critic_node(state: GraphState) -> Dict[str, Any]:
    """Critic：结构门禁 + 审查 JSON；回 critique 信封，未通过由 Supervisor 打回 Writer。"""
    role = "critic"
    tools = filter_tools_for_role(build_agent_tools(), role)
    llm = _bind_llm(tools, temperature=0)
    draft = state.get("draft") or ""
    brief = _latest_assign_brief(state, role)
    sys = SystemMessage(
        content=(
            "你是 Critic Worker。白名单工具：run_structure_gate、search_knowledge。"
            "先门禁再审查。工具回合可只发 tool_calls。"
            "最终输出 JSON："
            '{"reasoning":"...","result":"摘要","passed":true|false,"issues":[{"severity":"...","severity":"..."}]}。'
            "禁止自行路由。"
        )
    )
    msgs: List[BaseMessage] = [
        sys,
        HumanMessage(
            content=f"待审 PRD：\n{draft[:10000]}"
            + (f"\n\nSupervisor 任务：{brief}" if brief else "")
        ),
    ]
    msgs.extend(_recent_history(state, 10))
    resp = await llm.ainvoke(msgs)
    if isinstance(resp, AIMessage):
        resp = _name_aimessage(resp, role)
        resp, pol = _strip_unauthorized_tool_calls(resp, role, state)
    else:
        pol = {}
    text = _msg_text(resp)
    updates: Dict[str, Any] = {"messages": [resp], "worker_role": role, **pol}
    tool_calls = getattr(resp, "tool_calls", None) or []
    if not tool_calls:
        cot = parse_cot(text)
        parsed = _extract_json(text) or {}
        review = {
            "passed": parsed.get("passed", cot.get("passed", True)),
            "summary": cot.get("result") or parsed.get("summary") or text[:500],
            "issues": parsed.get("issues") or cot.get("issues") or [],
            "reasoning": cot.get("reasoning") or "",
        }
        if "passed" not in parsed and "passed" not in cot:
            review["passed"] = not bool(review.get("issues"))
        updates["review"] = review
        env = make_envelope(
            from_agent=role,
            to_agent="supervisor",
            msg_type="critique",
            payload={
                "reasoning": review.get("reasoning"),
                "result": review.get("summary"),
                "passed": review.get("passed"),
                "issues": review.get("issues"),
            },
            trace_id=_trace_id(state),
        )
        updates["a2a_inbox"] = append_a2a(state, env)
        updates["agent_dialogue"] = append_dialogue_from_a2a(state, env)
        if not cot.get("cot_ok"):
            deg = dict(updates.get("degradation") or state.get("degradation") or {})
            deg["cot_degraded"] = True
            updates["degradation"] = deg
    else:
        env = make_envelope(
            from_agent=role,
            to_agent="tools",
            msg_type="critique",
            payload={"reasoning": "tool_calls", "result": "(pending tools)"},
            trace_id=_trace_id(state),
        )
        updates["a2a_inbox"] = append_a2a(state, env)
        updates["agent_dialogue"] = append_dialogue_from_a2a(state, env)
    return updates


def human_gate_node(state: GraphState) -> Dict[str, Any]:
    """
    图内 HITL：interrupt 挂起，检查点记住位置；resume 后继续。

    跳过条件：HITL 关闭 / 无 job_id / 已审过且非 Harness 强制再审。
    timeout 决策默认当 approve，避免演示卡死（见 settings.hitl_timeout）。
    """
    from core.config import settings

    force = bool(state.get("force_hitl_review"))  # Harness high 失败可强制再审
    if (
        not settings.hitl_enabled
        or not (state.get("job_id") or "").strip()
        or (state.get("skip_hitl") and not force)
    ):
        note = "[human_gate] skipped (disabled or no job_id or already done)"
        env = make_envelope(
            from_agent="human_gate",
            to_agent="supervisor",
            msg_type="hitl_answer",
            payload={"result": note, "action": "approve"},
            trace_id=_trace_id(state),
        )
        return {
            "hitl_decision": {"action": "approve"},
            "skip_hitl": True,
            "cancelled": False,
            "force_hitl_review": False,
            "worker_role": "human_gate",
            "a2a_inbox": append_a2a(state, env),
            "agent_dialogue": append_dialogue_from_a2a(state, env),
            "messages": [_name_aimessage(AIMessage(content=note), "human_gate")],
        }

    ask = make_envelope(
        from_agent="human_gate",
        to_agent="human",
        msg_type="hitl_ask",
        payload={
            "result": "请审核多 Agent 协作产出的 PRD",
            "harness": state.get("harness"),
        },
        trace_id=_trace_id(state),
    )
    decision = interrupt(
        {
            "prompt": "请审核多 Agent 协作产出的 PRD：通过 / 按意见修改 / 取消"
            + ("（Harness 断言未通过，建议重点复核）" if force else ""),
            "actions": ["approve", "revise", "cancel"],
            "draft_preview": (state.get("draft") or "")[:1500],
            "review": state.get("review"),
            "harness": state.get("harness"),
            "a2a_preview": (state.get("a2a_inbox") or [])[-5:],
        }
    )
    if not isinstance(decision, dict):
        decision = {"action": "approve"}
    action = (decision.get("action") or "approve").strip()
    if action == "timeout":
        action = "approve"
        decision = {**decision, "action": "approve"}
    ans = make_envelope(
        from_agent="human",
        to_agent="human_gate",
        msg_type="hitl_answer",
        payload={"result": f"decision={action}", "action": action},
        trace_id=_trace_id(state),
    )
    inbox = append_a2a(state, ask)
    # append onto updated inbox
    inbox = list(inbox) + [ans]
    dialogue = list(state.get("agent_dialogue") or [])
    from services.graphs.a2a import project_dialogue_row

    dialogue.append(project_dialogue_row(ask))
    dialogue.append(project_dialogue_row(ans))
    return {
        "hitl_decision": decision,
        "skip_hitl": True,
        "force_hitl_review": False,
        "cancelled": action == "cancel",
        "worker_role": "human_gate",
        "a2a_inbox": inbox,
        "agent_dialogue": dialogue,
        "messages": [
            _name_aimessage(AIMessage(content=f"[human_gate] decision={action}"), "human_gate")
        ],
    }


def _route_after_supervisor(state: GraphState) -> str:
    """Supervisor 出口：Worker 名或进入 human_gate（FINISH）。"""
    nxt = state.get("next_speaker") or "FINISH"
    if nxt in ("researcher", "writer", "critic"):
        return nxt
    return "human_gate"


def _route_after_agent(state: GraphState) -> str:
    """Worker 出口：有 tool_calls → tools；人审 revise 收束 → end；否则回 Supervisor。"""
    msgs = state.get("messages") or []
    if not msgs:
        return "supervisor"
    last = msgs[-1]
    if getattr(last, "tool_calls", None):
        return "tools"
    hitl = state.get("hitl_decision") or {}
    # 修订轮写完后直接结束，避免再进一轮无限人审
    if state.get("skip_hitl") and hitl.get("action") == "revise":
        return "end"
    return "supervisor"


def _route_back_from_tools(state: GraphState) -> str:
    """工具执行完回到发起 tool_calls 的那个 Worker（看 AIMessage.name）。"""
    msgs = state.get("messages") or []
    for m in reversed(msgs):
        if isinstance(m, AIMessage) and (getattr(m, "tool_calls", None) or []):
            name = getattr(m, "name", None) or ""
            if name in ("researcher", "writer", "critic"):
                return name
            break
    role = state.get("worker_role")
    if role in ("researcher", "writer", "critic"):
        return role
    return "supervisor"


def _route_after_hitl(state: GraphState) -> str:
    """人审出口：revise → Writer 再写一轮；approve/cancel → END。"""
    hitl = state.get("hitl_decision") or {}
    action = (hitl.get("action") or "approve").strip()
    if action == "revise":
        return "revise"
    return "end"


_checkpointer = None  # 进程内单例，避免重复打开 SQLite 连接
_checkpointer_backend = ""
_checkpointer_conn = None  # aiosqlite.Connection（AsyncSqliteSaver 持有）


def _resolve_checkpoint_sqlite_path() -> Path:
    from core.config import settings

    raw = (settings.langgraph_checkpoint_sqlite_path or "").strip()
    if raw:
        path = Path(raw)
    else:
        path = Path(__file__).resolve().parents[2] / "data" / "langgraph_checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


async def aget_graph_checkpointer():
    """
    返回图级 checkpointer（async 安全）。

    默认 AsyncSqliteSaver：ainvoke / HITL interrupt 可跨进程 resume。
    同步 SqliteSaver 不支持 async，会导致协作图秒失败、PRD 空草稿。
    LANGGRAPH_CHECKPOINTER=memory 可回退 MemorySaver。
    """
    global _checkpointer, _checkpointer_backend, _checkpointer_conn
    from core.config import settings

    backend = (settings.langgraph_checkpointer or "sqlite").strip().lower()
    if _checkpointer is not None and _checkpointer_backend == backend:
        return _checkpointer

    if backend in {"memory", "mem", "MemorySaver".lower()}:
        _checkpointer = MemorySaver()
        _checkpointer_backend = "memory"
        logger.info("langgraph checkpointer=MemorySaver (in-process only)")
        return _checkpointer

    try:
        import aiosqlite
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    except ImportError as exc:  # pragma: no cover
        logger.warning(
            "AsyncSqliteSaver/aiosqlite missing (%s); falling back to MemorySaver",
            exc,
        )
        _checkpointer = MemorySaver()
        _checkpointer_backend = "memory"
        return _checkpointer

    db_path = _resolve_checkpoint_sqlite_path()
    _checkpointer_conn = await aiosqlite.connect(str(db_path))
    saver = AsyncSqliteSaver(_checkpointer_conn)
    await saver.setup()
    _checkpointer = saver
    _checkpointer_backend = "sqlite_async"
    logger.info("langgraph checkpointer=AsyncSqliteSaver path=%s", db_path)
    return _checkpointer


async def build_collaboration_graph():
    """
    组装并 compile 协作图。

    ToolNode 挂「工具全集」；真正权限靠：
    1) 各 Worker bind 前 filter_tools_for_role
    2) 节点内 _strip_unauthorized_tool_calls
    checkpointer 默认 AsyncSqliteSaver：人审 interrupt 可跨进程 resume。
    """
    tools = build_agent_tools()
    tool_node = ToolNode(tools)
    checkpointer = await aget_graph_checkpointer()

    g: StateGraph = StateGraph(GraphState)
    g.add_node("supervisor", supervisor_node)
    g.add_node("researcher", researcher_node)
    g.add_node("writer", writer_node)
    g.add_node("critic", critic_node)
    g.add_node("tools", tool_node)
    g.add_node("human_gate", human_gate_node)

    g.add_edge(START, "supervisor")  # 每次协作从主管开局
    g.add_conditional_edges(
        "supervisor",
        _route_after_supervisor,
        {
            "researcher": "researcher",
            "writer": "writer",
            "critic": "critic",
            "human_gate": "human_gate",
        },
    )
    for agent in ("researcher", "writer", "critic"):
        g.add_conditional_edges(
            agent,
            _route_after_agent,
            {"tools": "tools", "supervisor": "supervisor", "end": END},
        )
    g.add_conditional_edges(
        "tools",
        _route_back_from_tools,
        {
            "researcher": "researcher",
            "writer": "writer",
            "critic": "critic",
            "supervisor": "supervisor",
        },
    )
    g.add_conditional_edges(
        "human_gate",
        _route_after_hitl,
        {"revise": "writer", "end": END},  # 最多一轮人审修订
    )
    return g.compile(checkpointer=checkpointer)


_compiled = None  # 进程内单例，避免重复 compile


async def get_collaboration_graph():
    """懒加载编译图；测试可用 reset_collaboration_graph 清掉。"""
    global _compiled
    if _compiled is None:
        _compiled = await build_collaboration_graph()
    return _compiled


def reset_collaboration_graph() -> None:
    """测试/热更新：丢掉旧编译图与 checkpointer 单例。"""
    global _compiled, _checkpointer, _checkpointer_backend, _checkpointer_conn
    _compiled = None
    _checkpointer = None
    _checkpointer_backend = ""
    conn = _checkpointer_conn
    _checkpointer_conn = None
    if conn is not None:
        try:
            import asyncio

            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(conn.close())
            else:
                loop.run_until_complete(conn.close())
        except Exception:
            pass


def _finalize_result(
    final: Dict[str, Any], tool_trace: List[Dict[str, Any]], degradation: Dict[str, Any]
) -> Dict[str, Any]:
    """收尾：挂上 tool_trace、从检索轨迹抽出 citations、补 degradation 元数据。"""
    from services.rag.milvus_memory import milvus_memory_status

    out = dict(final)
    out.pop("__interrupt__", None)  # 内部字段不外泄给 Job 层
    out["tool_trace"] = tool_trace
    citations: List[Dict[str, Any]] = []
    for t in tool_trace:
        if t.get("tool") == "search_knowledge":
            try:
                body = json.loads(t.get("result_preview") or "{}")
                for c in body.get("citations") or []:
                    citations.append(c)
            except Exception:
                pass
    out["citations"] = citations
    out.setdefault("degradation", {}).update(degradation)
    out["degradation"]["milvus_memory"] = milvus_memory_status()
    out["degradation"]["hitl"] = "langgraph_interrupt"
    out["degradation"]["graph_version"] = "v3"
    out["degradation"]["checkpointer"] = _checkpointer_backend or "unknown"
    return out


def _initial_state(
    *,
    requirements_summary: Dict[str, Any],
    conversation_context: str,
    user_id: str,
    session_id: str,
    job_id: str,
    max_turns: int,
    tool_trace: List[Dict[str, Any]],
    degradation: Dict[str, Any],
) -> GraphState:
    tid = job_id or f"trace-{uuid.uuid4().hex[:10]}"
    return {
        "messages": [
            HumanMessage(
                content="请按 Supervisor-Worker 协作完成 PRD：先检索与记忆，再写作，再互评修订。"
            )
        ],
        "requirements_summary": requirements_summary or {},
        "conversation_context": conversation_context or "",
        "artifact": "prd",
        "draft": "",
        "review": None,
        "citations": [],
        "next_speaker": "researcher",
        "turn": 0,
        "max_turns": max_turns,
        "turn_budget": max_turns,
        "worker_role": "supervisor",
        "a2a_inbox": [],
        "trace_id": tid,
        "user_id": user_id,
        "session_id": session_id,
        "job_id": job_id,
        "degradation": degradation,
        "tool_trace": tool_trace,
        "agent_dialogue": [],
        "done": False,
        "hitl_decision": None,
        "skip_hitl": False,
        "cancelled": False,
        "harness": None,
        "force_hitl_review": False,
    }


async def run_collaboration_until_interrupt(
    *,
    requirements_summary: Dict[str, Any],
    conversation_context: str = "",
    user_id: str = "system",
    session_id: str = "",
    job_id: str = "",
    max_turns: int = 12,
    thread_id: Optional[str] = None,
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], str]:
    """
    跑到人审 interrupt 或自然结束。
    返回 (partial_state, interrupt_payload|None, thread_id)。
    runner 若拿到 payload，经 WS 等人审后再 resume_collaboration。
    """
    tool_trace: List[Dict[str, Any]] = []
    set_tool_context(user_id=user_id, session_id=session_id, tool_trace=tool_trace)
    from services.rag.milvus_memory import milvus_memory_status

    degradation: Dict[str, Any] = {"milvus_memory": milvus_memory_status(), "graph_version": "v3"}
    tid = thread_id or job_id or f"collab-{uuid.uuid4().hex[:12]}"
    config = {"configurable": {"thread_id": tid}}
    initial = _initial_state(
        requirements_summary=requirements_summary,
        conversation_context=conversation_context,
        user_id=user_id,
        session_id=session_id,
        job_id=job_id,
        max_turns=max_turns,
        tool_trace=tool_trace,
        degradation=degradation,
    )
    graph = await get_collaboration_graph()
    result = await graph.ainvoke(initial, config)
    payload = _interrupt_payload(result)
    if payload is not None:
        return _finalize_result(result, tool_trace, degradation), payload, tid
    return _finalize_result(result, tool_trace, degradation), None, tid


async def resume_collaboration(
    thread_id: str,
    decision: Dict[str, Any],
    *,
    tool_trace: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """用 Command(resume=decision) 从图内 interrupt 断点继续；thread_id 必须稳定（通常=job_id）。"""
    trace = tool_trace if tool_trace is not None else []
    set_tool_context(user_id="system", session_id="", tool_trace=trace)
    from services.rag.milvus_memory import milvus_memory_status

    graph = await get_collaboration_graph()
    config = {"configurable": {"thread_id": thread_id}}
    result = await graph.ainvoke(Command(resume=decision), config)
    again = _interrupt_payload(result)
    if again is not None:
        logger.warning("unexpected second interrupt, auto-approve")
        result = await graph.ainvoke(Command(resume={"action": "approve"}), config)
    return _finalize_result(result, trace, {"milvus_memory": milvus_memory_status(), "graph_version": "v3"})


async def run_collaboration(
    *,
    requirements_summary: Dict[str, Any],
    conversation_context: str = "",
    user_id: str = "system",
    session_id: str = "",
    job_id: str = "",
    max_turns: int = 12,
    hitl_decision: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """同步跑完一整次协作（无人在环时自动 approve）；单测 / 脚本入口。"""
    partial, payload, tid = await run_collaboration_until_interrupt(
        requirements_summary=requirements_summary,
        conversation_context=conversation_context,
        user_id=user_id,
        session_id=session_id,
        job_id=job_id,
        max_turns=max_turns,
    )
    if payload is None:
        return partial
    decision = hitl_decision or {"action": "approve"}
    return await resume_collaboration(
        tid,
        decision,
        tool_trace=list(partial.get("tool_trace") or []),
    )
