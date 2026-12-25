"""
供 LLM bind_tools 的真实工具（非模拟）。

每个工具直接打 RAG / Milvus / quality_gate；Agent 通过 tool_calls 触发，
由 LangGraph ToolNode 执行，结果以 ToolMessage 回灌对话。
"""

from __future__ import annotations  # 推迟注解

import json  # 工具返回统一 JSON 字符串，便于模型阅读
from typing import Any, Dict, List, Optional

from langchain_core.tools import StructuredTool  # 可 bind 的工具封装
from pydantic import BaseModel, Field  # 参数 schema，供模型填参


class _Ctx:
    """运行时注入：当前用户 / 方案 / 工具轨迹收集器（避免闭包满天飞）。"""

    user_id: str = "system"  # 默认系统身份
    session_id: str = ""  # 可选方案绑定
    tool_trace: List[Dict[str, Any]] = []  # 观测轨迹


_ctx = _Ctx()  # 进程内单例上下文（一次协作任务内由 set_tool_context 重置）


def set_tool_context(
    *,
    user_id: str = "system",
    session_id: str = "",
    tool_trace: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """在跑图前注入隔离身份与可写 trace 列表。"""
    _ctx.user_id = user_id or "system"
    _ctx.session_id = session_id or ""
    # 传入同一 list 引用，图内外都能看到追加
    _ctx.tool_trace = tool_trace if tool_trace is not None else []


def _trace(name: str, args: Dict[str, Any], result_preview: str) -> None:
    """记录一次真实工具调用，供 WS / 导出观测。"""
    _ctx.tool_trace.append(
        {
            "tool": name,  # 工具名
            "args": args,  # 入参摘要
            "result_preview": (result_preview or "")[:500],  # 结果截断防爆
        }
    )


class SearchKnowledgeArgs(BaseModel):
    """search_knowledge 的参数 schema。"""

    query: str = Field(description="检索查询，中英文均可")
    collection: Optional[str] = Field(
        default=None,
        description="可选：skills | uploads | deliveries；省略则全库",
    )
    top_k: int = Field(default=5, description="返回条数")


def _search_knowledge(query: str, collection: Optional[str] = None, top_k: int = 5) -> str:
    """真实检索 skills/uploads/deliveries，带引用。"""
    from services.rag.retriever import search_with_citations  # 延迟导入避免环依赖

    try:
        cols = [collection] if collection else None  # 单集合或全库
        pack = search_with_citations(
            query,
            user_id=_ctx.user_id,  # 按用户隔离上传物
            collections=cols,
            top_k=max(1, int(top_k)),
        )
        cites = pack.get("citations") or []
        payload = {
            "citations": cites[: max(1, int(top_k))],
            "context_block": (pack.get("context_block") or "")[:3000],
            "degradation": pack.get("degradation") or {},  # 是否 milvus 降级等
        }
    except Exception as exc:
        payload = {"error": str(exc), "citations": []}  # 失败不炸图，返回错误 JSON
    text = json.dumps(payload, ensure_ascii=False)
    _trace("search_knowledge", {"query": query, "collection": collection}, text)
    return text


class SearchMemoryArgs(BaseModel):
    """search_agent_memory 参数。"""

    query: str = Field(description="在 Milvus 记忆库中检索的查询")
    top_k: int = Field(default=5, description="返回条数")


def _search_agent_memory(query: str, top_k: int = 5) -> str:
    """真实检索 Milvus 记忆集合。"""
    from services.rag.milvus_memory import search_memory

    try:
        pack = search_memory(
            query,
            user_id=_ctx.user_id,
            session_id=_ctx.session_id or None,
            top_k=max(1, int(top_k)),
        )
    except Exception as exc:
        pack = {"results": [], "error": str(exc)}
    text = json.dumps(pack, ensure_ascii=False)
    _trace("search_agent_memory", {"query": query}, text)
    return text


class SaveMemoryArgs(BaseModel):
    """save_agent_memory 参数。"""

    text: str = Field(description="要写入 Milvus 的记忆正文")
    memory_type: str = Field(
        default="note",
        description="记忆类型：note | decision | finding | preference",
    )


def _save_agent_memory(text: str, memory_type: str = "note") -> str:
    """真实 upsert 一条记忆到 Milvus。"""
    from services.rag.milvus_memory import save_memory

    try:
        info = save_memory(
            text,
            user_id=_ctx.user_id,
            session_id=_ctx.session_id,
            memory_type=memory_type or "note",
        )
    except Exception as exc:
        info = {"error": str(exc)}
    out = json.dumps(info, ensure_ascii=False)
    _trace("save_agent_memory", {"memory_type": memory_type, "chars": len(text or "")}, out)
    return out


class QualityGateArgs(BaseModel):
    """run_structure_gate 参数。"""

    doc_type: str = Field(description="文档类型：prd | api-docs | prompts")
    content: str = Field(description="待门禁检查的正文")


def _run_structure_gate(doc_type: str, content: str) -> str:
    """真实跑结构质量门禁（不调 LLM）。"""
    from services.quality_gate import run_quality_gate

    gate = run_quality_gate(doc_type or "prd", content or "", {})
    text = json.dumps(gate, ensure_ascii=False)
    _trace("run_structure_gate", {"doc_type": doc_type}, text)
    return text


class McpSlugifyArgs(BaseModel):
    """经 MCP Client 调用外部 Utility MCP 的 slugify。"""

    text: str = Field(description="要转成 slug 的文本")
    max_len: int = Field(default=48, description="最大长度")


def _mcp_get_utc_time() -> str:
    """经 MCP Client 调用外部 Utility MCP 的 get_utc_time（非本进程直调）。"""
    from core.config import settings
    from services.mcp_client import call_mcp_tool_sync

    if not settings.mcp_client_enabled:
        text = json.dumps({"ok": False, "error": "mcp_client_disabled"}, ensure_ascii=False)
        _trace("mcp_get_utc_time", {}, text)
        return text
    pack = call_mcp_tool_sync("get_utc_time", {})
    text = json.dumps(pack, ensure_ascii=False)
    _trace("mcp_get_utc_time", {}, text)
    return text


def _mcp_slugify_text(text: str, max_len: int = 48) -> str:
    """经 MCP Client 调用外部 Utility MCP 的 slugify_text。"""
    from core.config import settings
    from services.mcp_client import call_mcp_tool_sync

    if not settings.mcp_client_enabled:
        out = json.dumps({"ok": False, "error": "mcp_client_disabled"}, ensure_ascii=False)
        _trace("mcp_slugify_text", {"text": text}, out)
        return out
    pack = call_mcp_tool_sync("slugify_text", {"text": text, "max_len": int(max_len)})
    out = json.dumps(pack, ensure_ascii=False)
    _trace("mcp_slugify_text", {"text": (text or "")[:80], "max_len": max_len}, out)
    return out


def build_agent_tools() -> List[StructuredTool]:
    """构造可 bind_tools 的工具列表（全部真实实现）。"""
    tools = [
        StructuredTool.from_function(
            func=_search_knowledge,
            name="search_knowledge",
            description="检索 skills/uploads/deliveries 知识库，返回引用与上下文。写 PRD 前必须先检索。",
            args_schema=SearchKnowledgeArgs,
        ),
        StructuredTool.from_function(
            func=_search_agent_memory,
            name="search_agent_memory",
            description="在 Milvus 向量记忆库中检索本用户历史记忆（决策、发现、偏好）。",
            args_schema=SearchMemoryArgs,
        ),
        StructuredTool.from_function(
            func=_save_agent_memory,
            name="save_agent_memory",
            description="把重要发现或决策写入 Milvus 记忆库，供后续 Agent/会话复用。",
            args_schema=SaveMemoryArgs,
        ),
        StructuredTool.from_function(
            func=_run_structure_gate,
            name="run_structure_gate",
            description="对草稿跑结构质量门禁（章节完整性等），返回 passed/issues。",
            args_schema=QualityGateArgs,
        ),
    ]
    # MCP Client：调用外部 Utility MCP（stdio），与直连 Python API 区分开
    from core.config import settings

    if settings.mcp_client_enabled:
        tools.extend(
            [
                StructuredTool.from_function(
                    func=_mcp_get_utc_time,
                    name="mcp_get_utc_time",
                    description=(
                        "通过 MCP Client 调用外部 Utility MCP 获取 UTC 时间。"
                        "用于演示/记录生成时间戳；走协议调用，不是本进程函数直调。"
                    ),
                ),
                StructuredTool.from_function(
                    func=_mcp_slugify_text,
                    name="mcp_slugify_text",
                    description=(
                        "通过 MCP Client 调用外部 Utility MCP，把文本压成 slug（文件名/ID 友好）。"
                    ),
                    args_schema=McpSlugifyArgs,
                ),
            ]
        )
    return tools
