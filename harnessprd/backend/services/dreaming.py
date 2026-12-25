"""
Dreaming 离线反思模块。

设计意图：
- 热路径：协作中 save_agent_memory 照常写「原始记忆」
- 冷路径：本模块拉取近期记忆 → LLM/Mock 压缩 → 以 memory_type=dream 写回
- 隔离：不直接改生产草稿、不绕过白名单打真实写操作 MCP；独立 API 触发

入口：POST /api/knowledge/memory/dream（见 api/knowledge.py）
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _mock_dream_text(memories: List[Dict[str, Any]]) -> str:
    """无真实 LLM（或 mock 模式）时的占位巩固文案，保证链路可演示。"""
    bullets = []
    for m in memories[:8]:
        t = (m.get("text") or "").strip().replace("\n", " ")
        if t:
            bullets.append(f"- ({m.get('memory_type') or 'note'}) {t[:160]}")
    body = "\n".join(bullets) if bullets else "- （暂无原始记忆，写入占位洞察）"
    return (
        "【Dreaming 离线反思】\n"
        "## 洞察\n将近期协作记忆压缩为可检索偏好与风险。\n"
        "## 原始摘录\n"
        f"{body}\n"
        "## 待办\n- 下次生成前优先检索 dream 类型记忆\n"
    )


async def _llm_dream_text(memories: List[Dict[str, Any]]) -> str:
    """调用 LLM 把原始记忆压成可检索 Markdown；失败/空结果回退 mock。"""
    from core.config import settings
    from services.llm_factory import get_llm

    if settings.llm_provider_mode == "mock":
        return _mock_dream_text(memories)

    # 只送前 12 条、每条截断，控制 Token
    blob = json.dumps(
        [{"type": m.get("memory_type"), "text": (m.get("text") or "")[:400]} for m in memories[:12]],
        ensure_ascii=False,
        indent=2,
    )
    llm = get_llm(temperature=0.2)
    from langchain_core.messages import HumanMessage, SystemMessage

    resp = await llm.ainvoke(
        [
            SystemMessage(
                content=(
                    "你是记忆巩固助手（Dreaming）。把原始记忆压缩成中文 Markdown："
                    "含「洞察 / 偏好 / 风险 / 待办」四段，简洁可检索，不要编造未出现的事实。"
                )
            ),
            HumanMessage(content=f"原始记忆 JSON：\n{blob}"),
        ]
    )
    content = getattr(resp, "content", "") or ""
    # 部分提供商返回 content 为 block 列表
    if isinstance(content, list):
        content = "".join(
            (p.get("text") if isinstance(p, dict) else str(p)) for p in content
        )
    text = str(content).strip()
    return text or _mock_dream_text(memories)


async def run_dreaming(
    *,
    user_id: str = "system",
    session_id: str = "",
    limit: int = 20,
) -> Dict[str, Any]:
    """
    完整冷路径：list 近期记忆 → 压缩 → save_memory(memory_type=dream)。

    exclude_types=["dream"]：避免把旧梦再梦一遍造成循环膨胀。
    """
    from services.rag.milvus_memory import list_recent_memories, save_memory

    listed = list_recent_memories(
        user_id=user_id,
        session_id=session_id or None,
        limit=limit,
        exclude_types=["dream"],
    )
    memories = list(listed.get("results") or [])
    dream_text = await _llm_dream_text(memories)
    try:
        info = save_memory(
            dream_text,
            user_id=user_id or "system",
            session_id=session_id or "",
            memory_type="dream",  # 检索侧可对 dream 加权 boost
        )
    except Exception as exc:
        logger.exception("dreaming save failed")
        return {
            "ok": False,
            "error": str(exc),
            "source_count": len(memories),
            "dream_preview": dream_text[:500],
        }
    return {
        "ok": True,
        "dream_id": info.get("id"),
        "memory_type": "dream",
        "source_count": len(memories),
        "chars": info.get("chars"),
        "mode": info.get("mode"),  # milvus / lite 等实际写入模式
        "dream_preview": dream_text[:800],
    }
