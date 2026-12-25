"""
双路检索 + RRF + 引用（完整版）。

路径 A：BM25（SQLite）
路径 B：向量（默认 Milvus Lite Collection；挂了回退进程缓存）
融合：Reciprocal Rank Fusion
降级：milvus_degraded 写入结果，主流程继续。
"""

from __future__ import annotations  # 推迟注解

from typing import Any, Dict, List, Optional  # 类型

from core.config import settings  # rag_top_k
from services.rag.bm25_store import bm25_search  # 稀疏检索
from services.rag.milvus_store import status as milvus_status  # 探活
from services.rag.milvus_store import vector_search  # 稠密检索


def rrf_fuse(
    ranked_lists: List[List[Dict[str, Any]]],  # 多路已排序结果
    *,
    k: int = 60,  # RRF 常数
    top_k: int = 8,  # 输出条数
) -> List[Dict[str, Any]]:
    """Reciprocal Rank Fusion：按 1/(k+rank) 累加分。"""
    scores: Dict[str, float] = {}  # doc_id → 融合分
    payloads: Dict[str, Dict[str, Any]] = {}  # doc_id → 原文条目
    for results in ranked_lists:
        for rank, item in enumerate(results):
            doc_id = item.get("id") or f"anon-{rank}"  # 缺 id 时兜底
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
            if doc_id not in payloads:
                payloads[doc_id] = dict(item)  # 首次见到保存
            else:
                # 标记来自多路
                payloads[doc_id]["retriever"] = (
                    f"{payloads[doc_id].get('retriever')}+{item.get('retriever')}"
                )
    ordered = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:top_k]
    out = []
    for doc_id, score in ordered:
        row = payloads[doc_id]
        row["rrf_score"] = score  # 融合分
        out.append(row)
    return out


def hybrid_search(
    query: str,
    *,
    user_id: Optional[str] = None,
    collection: Optional[str] = None,
    top_k: int | None = None,
) -> Dict[str, Any]:
    """单集合双路检索并 RRF。"""
    k = top_k or settings.rag_top_k
    bm25 = bm25_search(query, user_id=user_id, collection=collection, top_k=k)
    vectors = vector_search(query, user_id=user_id, collection=collection, top_k=k)
    fused = rrf_fuse([bm25, vectors], top_k=k)
    milvus = milvus_status()
    return {
        "results": fused,
        "degradation": {
            "milvus_degraded": not milvus.get("available"),  # True=已降级
            "bm25_hits": len(bm25),
            "vector_hits": len(vectors),
        },
    }


def search_with_citations(
    query: str,
    *,
    user_id: Optional[str] = None,
    collections: Optional[List[str]] = None,
    top_k: int | None = None,
) -> Dict[str, Any]:
    """跨集合检索并附 citation / context_block。"""
    cols = collections or ["skills", "uploads", "deliveries"]  # 三库
    all_results: List[Dict[str, Any]] = []
    degradation: Dict[str, Any] = {}
    for col in cols:
        pack = hybrid_search(query, user_id=user_id, collection=col, top_k=top_k)
        degradation.update(pack.get("degradation") or {})
        for item in pack["results"]:
            meta = item.get("metadata") or {}
            all_results.append(
                {
                    **item,
                    "citation": {
                        "chunk_id": item.get("id"),
                        "collection": item.get("collection") or col,
                        "title": meta.get("title") or meta.get("filename") or item.get("id"),
                        "source": meta.get("source") or col,
                        "snippet": (item.get("content") or "")[:240],
                    },
                }
            )
    # 跨集合再按 rrf_score 排序截断
    all_results.sort(key=lambda x: x.get("rrf_score") or x.get("score") or 0, reverse=True)
    top = all_results[: (top_k or settings.rag_top_k)]
    return {
        "results": top,
        "citations": [r["citation"] for r in top],
        "degradation": degradation,
        "context_block": _format_context(top),
    }


def _format_context(results: List[Dict[str, Any]]) -> str:
    """拼进 prompt 的引用上下文块。"""
    if not results:
        return ""
    lines = ["## 检索参考（请优先依据下列引用，避免无依据断言）", ""]
    for i, r in enumerate(results, 1):
        cite = r.get("citation") or {}
        lines.append(f"[{i}] ({cite.get('collection')}) {cite.get('title')}")
        lines.append(r.get("content") or "")
        lines.append("")
    return "\n".join(lines)
