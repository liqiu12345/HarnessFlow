"""
Mock LLM Provider：无外部 KEY 时演示全链路。

支持 bind_tools → 真实发出 tool_calls（非假跳过），再消费 ToolMessage 继续。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator, List, Optional, Sequence

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage


class MockChatModel:
    """最小 Chat 模型：ainvoke / astream / bind_tools 兼容协作图。"""

    def __init__(self, temperature: float = 0.0, bound_tools: Optional[Sequence[Any]] = None):
        self.temperature = temperature
        self.model = "mock-llm"
        self._bound_tools = list(bound_tools or [])

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> "MockChatModel":
        return MockChatModel(temperature=self.temperature, bound_tools=tools)

    def _tool_names(self) -> List[str]:
        names = []
        for t in self._bound_tools:
            name = getattr(t, "name", None) or getattr(t, "__name__", None)
            if name:
                names.append(str(name))
        return names

    def _already_called(self, messages: List[BaseMessage], tool_name: str) -> bool:
        for m in messages:
            if isinstance(m, AIMessage):
                for tc in getattr(m, "tool_calls", None) or []:
                    if (tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)) == tool_name:
                        return True
        return False

    def _pending_tool_call(self, messages: List[BaseMessage]) -> Optional[dict]:
        """按角色决定本轮该发的真实 tool_call（走 ToolNode，不是模拟结果）。"""
        if not self._bound_tools:
            return None
        names = set(self._tool_names())
        joined = "\n".join(_content_of(m) for m in messages)
        # Critic：先跑门禁
        if "Critic Agent" in joined and "run_structure_gate" in names:
            if not self._already_called(messages, "run_structure_gate"):
                draft = ""
                for m in reversed(messages):
                    t = _content_of(m)
                    if "待审 PRD" in t or t.lstrip().startswith("#"):
                        draft = t[-4000:]
                        break
                return {
                    "name": "run_structure_gate",
                    "args": {"doc_type": "prd", "content": draft or "# Mock draft\n## 概述\n"},
                }
            return None
        # Researcher：按序真实调用三件套
        if "Researcher Agent" in joined:
            seq = [
                ("search_knowledge", {"query": "PRD MVP 功能 需求", "top_k": 5}),
                ("search_agent_memory", {"query": "产品决策", "top_k": 3}),
                ("mcp_get_utc_time", {}),
                (
                    "save_agent_memory",
                    {
                        "text": "Mock 协作：已完成知识检索，准备撰写 PRD。",
                        "memory_type": "finding",
                    },
                ),
            ]
            for name, args in seq:
                if name in names and not self._already_called(messages, name):
                    return {"name": name, "args": args}
            return None
        return None

    def _reply_for(self, messages: List[BaseMessage]) -> str:
        joined = "\n".join(_content_of(m) for m in messages)
        lower = joined.lower()
        # Supervisor 路由 JSON（V3：含 brief）
        if "Supervisor" in joined or "只负责路由" in joined or "下一位发言者" in joined:
            if "researcher" not in joined.lower() and "Researcher" not in joined:
                return json.dumps(
                    {
                        "next": "researcher",
                        "reason": "mock: need evidence",
                        "brief": "检索知识库与记忆",
                    },
                    ensure_ascii=False,
                )
            if "草稿长度=0" in joined or ("draft" in lower and "长度=0" in joined):
                return json.dumps(
                    {
                        "next": "writer",
                        "reason": "mock: no draft",
                        "brief": "撰写完整 PRD",
                    },
                    ensure_ascii=False,
                )
            if "审查=null" in joined or "审查=None" in joined:
                return json.dumps(
                    {
                        "next": "critic",
                        "reason": "mock: need review",
                        "brief": "结构门禁与审查",
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"next": "FINISH", "reason": "mock: done", "brief": "进入人审"},
                ensure_ascii=False,
            )

        if "Researcher" in joined and ("Worker" in joined or "Agent" in joined):
            return json.dumps(
                {
                    "reasoning": "已完成知识/记忆检索，证据足够。",
                    "result": "证据要点：MVP、HITL、RAG；建议 Writer 开写 PRD。",
                },
                ensure_ascii=False,
            )
        if "Critic" in joined and ("Worker" in joined or "Agent" in joined):
            return json.dumps(
                {
                    "reasoning": "结构门禁与事实抽检通过。",
                    "result": "Mock Critic：结构完整，协作审查通过。",
                    "passed": True,
                    "issues": [],
                },
                ensure_ascii=False,
            )
        if "Writer" in joined and ("Worker" in joined or "Agent" in joined or "PRD Markdown" in joined):
            prd = (
                "# Mock PRD（多 Agent 协作 V3）\n\n"
                "## 1. 产品概述\n本文件由 Mock LLM + 真实工具调用协作生成。\n\n"
                "## 2. 目标用户\n产品经理、全栈工程师。\n\n"
                "## 3. MVP 功能\n- 结构化需求录入\n- 澄清对话\n- StateGraph Supervisor-Worker\n"
                "- Milvus 记忆读写\n- MCP Client / HITL / Harness 断言\n\n"
                "## 4. 非功能需求\n- 刷新可重连 Job\n- JWT 用户隔离\n"
            )
            return json.dumps(
                {"reasoning": "按摘要扩写完整 PRD 章节。", "result": prd},
                ensure_ascii=False,
            )
        if "接口文档" in joined or ("api-docs" in lower and "Writer Agent" not in joined):
            return (
                "# Mock API Docs\n\n"
                "## 概述\n演示用接口文档。\n\n"
                "## 认证\nBearer Token\n\n"
                "## 端点\n### GET /health\n返回服务状态。\n"
            )
        if "提示词" in joined or ("prompt" in lower and "Writer Agent" not in joined):
            return (
                "# Mock Prompts\n\n"
                "## 系统提示词\n你是资深工程师，按 PRD 实现功能。\n\n"
                "## 任务拆解\n1. 搭建骨架\n2. 实现 MVP\n"
            )
        # 默认 PRD
        return (
            "# Mock PRD（多 Agent 协作）\n\n"
            "## 1. 产品概述\n本文件由 Mock LLM + 真实工具调用协作生成。\n\n"
            "## 2. 目标用户\n产品经理、全栈工程师。\n\n"
            "## 3. MVP 功能\n- 结构化需求录入\n- 澄清对话\n- StateGraph 多 Agent 协作生成\n"
            "- Milvus 记忆读写\n\n"
            "## 4. 非功能需求\n- 刷新可重连 Job\n- JWT 用户隔离\n"
        )

    async def ainvoke(self, messages: List[BaseMessage], **kwargs: Any) -> AIMessage:
        await asyncio.sleep(0.01)
        pending = self._pending_tool_call(messages)
        if pending:
            call_id = f"call_{uuid.uuid4().hex[:12]}"
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": pending["name"],
                        "args": pending["args"],
                        "id": call_id,
                        "type": "tool_call",
                    }
                ],
            )
        return AIMessage(content=self._reply_for(messages))

    async def astream(self, messages: List[BaseMessage], **kwargs: Any) -> AsyncIterator[AIMessage]:
        text = self._reply_for(messages)
        chunk_size = 40
        for i in range(0, len(text), chunk_size):
            await asyncio.sleep(0.005)
            yield AIMessage(content=text[i : i + chunk_size])


def _content_of(m: BaseMessage) -> str:
    c = getattr(m, "content", "") or ""
    if isinstance(c, list):
        return " ".join(
            (p.get("text") if isinstance(p, dict) else str(p)) for p in c  # type: ignore[union-attr]
        )
    return str(c)
