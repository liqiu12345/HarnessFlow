"""
配置树集中视图（完整版）：JWT / Redis / Milvus / RAG / 飞行上限 / 预算 / HITL。

供 GET /api/config/runtime；HITL/Redis/Milvus 默认均为开启，挂了在 status 里体现 degraded。
"""

from __future__ import annotations  # 推迟注解

from typing import Any, Dict  # 返回字典

from core.config import settings  # 全局配置
from services.rag.milvus_store import status as milvus_status  # Milvus 探活
from services.redis_snapshot import redis_status  # Redis 探活


def runtime_config_tree() -> Dict[str, Any]:
    """聚合运行时配置，便于面试讲解与前端调试页。"""
    try:
        from services.rag.milvus_memory import milvus_memory_status

        memory_status = milvus_memory_status()
    except Exception as exc:
        memory_status = {"ok": False, "error": str(exc)}
    try:
        from services.mcp_client import describe_mcp_client

        mcp_client_info = describe_mcp_client()
    except Exception as exc:
        mcp_client_info = {"ok": False, "error": str(exc)}
    return {
        "auth": {
            "jwt_expire_minutes": settings.jwt_expire_minutes,  # token 有效期
            "seed_users": ["admin", "member"],  # 空库种子账号
        },
        "jobs": {
            "max_inflight_jobs": settings.max_inflight_jobs,  # 飞行 Semaphore
        },
        "redis": redis_status(),  # enabled/available/degraded
        "milvus": milvus_status(),  # Lite RAG Collection I/O
        "milvus_memory": memory_status,  # Lite 记忆库 Collection I/O
        "graph": {
            "version": "v3",
            "prd": "langgraph_stategraph_multi_agent_v3",
            "agents": ["supervisor", "researcher", "writer", "critic", "human_gate"],
            "pattern": "supervisor_worker",
            "hitl": "langgraph.types.interrupt + Command(resume=...)",
            "checkpointer": (
                "AsyncSqliteSaver"
                if str(getattr(settings, "langgraph_checkpointer", "sqlite")).lower()
                not in {"memory", "mem"}
                else "MemorySaver"
            ),
            "a2a": "services/graphs/a2a.py",
            "tool_policy": "services/graphs/tool_policy.py",
            "cot": "reasoning+result JSON",
            "harness_assert": "services/harness_assert.py",
            "dreaming": "POST /api/knowledge/memory/dream",
            "tools": [
                "search_knowledge",
                "search_agent_memory",
                "save_agent_memory",
                "run_structure_gate",
                "mcp_get_utc_time",
                "mcp_slugify_text",
            ],
            "mcp_server": "backend/mcp_server.py",
            "mcp_client": "services/mcp_client.py → mcp_ext/utility_server.py",
        },
        "v3_capabilities": [
            "supervisor_worker",
            "mcp_server_client",
            "hitl_interrupt",
            "harness_assert",
            "dreaming",
            "worker_tool_whitelist",
            "a2a_envelope",
            "cot",
        ],
        "rag": {
            "embedding_model": settings.rag_embedding_model,
            "chunk_size": settings.rag_chunk_size,
            "chunk_overlap": settings.rag_chunk_overlap,
            "top_k": settings.rag_top_k,
        },
        "budget": {
            "context_budget_tokens": settings.context_budget_tokens,
            "chat_history_budget": settings.chat_history_budget,
            "single_call_input_budget": settings.single_call_input_budget,
            "token_budget_mode": settings.token_budget_mode,
        },
        "hitl": {
            "enabled": settings.hitl_enabled,  # 完整版默认 True
            "timeout_seconds": settings.hitl_timeout_seconds,  # 超时→approve
        },
        "llm": {
            "provider_mode": settings.llm_provider_mode,  # real | mock
            "default_provider": settings.default_llm_provider,
            "default_model": settings.default_llm_model,
        },
        "mcp_client": mcp_client_info,
        "degrade_policy": {
            "redis": "skip_snapshot_sqlite_authoritative",
            "milvus": "lite_first_else_bm25_plus_process_cache",
            "hitl_timeout": "treat_as_approve",
            "llm_no_key": "set_LLM_PROVIDER_MODE=mock",
            "mcp_client": "mcp_client_enabled=false 可关闭；连接失败不影响主 RAG",
        },
    }
