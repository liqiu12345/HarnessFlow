"""Graph 可调用工具（亦供评测 / Fake）。

LLM 真实 tool_calls 请用 lc_tools.build_agent_tools() + bind_tools。
本模块保留同步 Python API，供评测脚本与 MCP 复用。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from services.quality_gate import run_quality_gate
from services.rag.retriever import search_with_citations
from services.requirements_readiness import assess_requirements_readiness
from services.token_estimator import estimate_tokens


def search_skills(query: str, *, user_id: Optional[str] = None, top_k: int = 5) -> Dict[str, Any]:
    return search_with_citations(query, user_id=user_id, collections=["skills"], top_k=top_k)


def save_milvus_memory(
    text: str,
    *,
    user_id: str = "system",
    session_id: str = "",
    memory_type: str = "note",
) -> Dict[str, Any]:
    from services.rag.milvus_memory import save_memory

    return save_memory(text, user_id=user_id, session_id=session_id, memory_type=memory_type)


def search_milvus_memory(
    query: str,
    *,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    from services.rag.milvus_memory import search_memory

    return search_memory(query, user_id=user_id, session_id=session_id, top_k=top_k)


def search_similar_deliveries(
    query: str, *, user_id: Optional[str] = None, top_k: int = 5
) -> Dict[str, Any]:
    return search_with_citations(query, user_id=user_id, collections=["deliveries"], top_k=top_k)


def search_uploads(query: str, *, user_id: Optional[str] = None, top_k: int = 5) -> Dict[str, Any]:
    return search_with_citations(query, user_id=user_id, collections=["uploads"], top_k=top_k)


def get_chunk(chunk_id: str) -> Optional[Dict[str, Any]]:
    from db.database import get_connection
    import json

    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM knowledge_chunks WHERE id = ?", (chunk_id,)
        ).fetchone()
    if not row:
        return None
    meta = {}
    if row["metadata_json"]:
        try:
            meta = json.loads(row["metadata_json"])
        except Exception:
            pass
    return {
        "id": row["id"],
        "content": row["content"],
        "collection": row["collection"],
        "metadata": meta,
    }


def get_version(session_id: str, doc_type: str, version_id: str) -> Dict[str, Any]:
    from services.document_version_service import get_version as _get

    return _get(session_id, doc_type, version_id)


def tool_run_quality_gate(doc_type: str, content: str, context: Optional[Dict] = None) -> Dict[str, Any]:
    return run_quality_gate(doc_type, content, context or {})


def check_requirements_readiness(summary: Dict[str, Any]) -> Dict[str, Any]:
    return assess_requirements_readiness(summary, None)


def estimate_token_budget(text: str, *, step: str = "estimate") -> Dict[str, Any]:
    # estimate_tokens 接受 messages；这里包一层简单字符串
    from langchain_core.messages import HumanMessage

    return estimate_tokens([HumanMessage(content=text)], step=step, model="estimate")
