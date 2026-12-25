"""
HarnessPRD MCP Server（真实落地）。

用官方 MCP Python SDK FastMCP 暴露与 Agent 相同的真实工具：
- search_knowledge
- search_agent_memory / save_agent_memory（Milvus）
- run_structure_gate

启动（stdio，供 Cursor / Claude Desktop 接入）：
    cd backend
    python mcp_server.py

或：
    python -m mcp_server
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# 保证以脚本启动时能 import services.*
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "HarnessPRD",
    instructions=(
        "HarnessPRD 工具：知识检索、Milvus 记忆读写、结构质量门禁。"
        "与后端 LangGraph 多 Agent 使用同一套真实实现。"
    ),
)


@mcp.tool()
def search_knowledge(query: str, collection: str = "", top_k: int = 5, user_id: str = "system") -> str:
    """检索 skills/uploads/deliveries 知识库，返回引用 JSON。"""
    from services.rag.retriever import search_with_citations

    cols = [collection] if collection.strip() else None
    pack = search_with_citations(query, user_id=user_id or "system", collections=cols, top_k=top_k)
    return json.dumps(
        {
            "citations": pack.get("citations") or [],
            "context_block": (pack.get("context_block") or "")[:3000],
            "degradation": pack.get("degradation") or {},
        },
        ensure_ascii=False,
    )


@mcp.tool()
def search_agent_memory(query: str, user_id: str = "system", session_id: str = "", top_k: int = 5) -> str:
    """在 Milvus 记忆库向量检索历史记忆。"""
    from services.rag.milvus_memory import search_memory

    pack = search_memory(
        query,
        user_id=user_id or None,
        session_id=session_id or None,
        top_k=top_k,
    )
    return json.dumps(pack, ensure_ascii=False)


@mcp.tool()
def save_agent_memory(
    text: str,
    user_id: str = "system",
    session_id: str = "",
    memory_type: str = "note",
) -> str:
    """把一条记忆真实写入 Milvus（remote 或 Lite）。"""
    from services.rag.milvus_memory import save_memory

    info = save_memory(
        text,
        user_id=user_id or "system",
        session_id=session_id or "",
        memory_type=memory_type or "note",
    )
    return json.dumps(info, ensure_ascii=False)


@mcp.tool()
def run_structure_gate(doc_type: str, content: str) -> str:
    """对文档跑结构质量门禁。"""
    from services.quality_gate import run_quality_gate

    return json.dumps(run_quality_gate(doc_type or "prd", content or "", {}), ensure_ascii=False)


@mcp.tool()
def milvus_status() -> str:
    """查看 Milvus 记忆库连接状态（remote / lite / failed）。"""
    from services.rag.milvus_memory import milvus_memory_status

    return json.dumps(milvus_memory_status(), ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
