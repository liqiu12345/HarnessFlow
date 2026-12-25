"""
BM25 检索：基于 SQLite knowledge_chunks。

Milvus 挂了时的主力稀疏检索；rank_bm25 缺失时再降级为词重叠计数。
"""

from __future__ import annotations  # 推迟注解

import json  # metadata_json 反序列化
import re  # 中英混合分词
from typing import Any, Dict, List, Optional  # 类型

from db.database import get_connection  # SQLite

try:
    from rank_bm25 import BM25Okapi  # 标准 BM25
except ImportError:  # pragma: no cover
    BM25Okapi = None  # type: ignore  # 缺依赖 → overlap 降级


def _tokenize(text: str) -> List[str]:
    """中英混合粗分词：单字汉字 + 英文数字词。"""
    parts = re.findall(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+", (text or "").lower())
    return parts or ["_"]  # 空文本给一个占位 token


def load_chunks(
    *,
    user_id: Optional[str] = None,  # 用户隔离；可看 system 公共块
    collection: Optional[str] = None,  # skills / uploads / deliveries
    limit: int = 5000,  # 防止全表过大
) -> List[Dict[str, Any]]:
    """从 SQLite 加载待检索块。"""
    clauses = []  # WHERE 子句片段
    params: list = []  # 绑定参数
    if user_id:
        clauses.append("(user_id = ? OR user_id = 'system')")  # 自己的 + 系统 skills
        params.append(user_id)
    if collection:
        clauses.append("collection = ?")  # 分集合
        params.append(collection)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""  # 拼 WHERE
    sql = f"""
        SELECT id, upload_id, user_id, collection, chunk_index, content, metadata_json
        FROM knowledge_chunks
        {where}
        ORDER BY created_at DESC
        LIMIT ?
    """
    params.append(limit)  # LIMIT 绑定
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()  # 查询
    out = []
    for row in rows:
        meta = {}
        if row["metadata_json"]:
            try:
                meta = json.loads(row["metadata_json"])  # 解析元数据
            except json.JSONDecodeError:
                meta = {}  # 坏 JSON 忽略
        out.append(
            {
                "id": row["id"],
                "upload_id": row["upload_id"],
                "user_id": row["user_id"],
                "collection": row["collection"],
                "chunk_index": row["chunk_index"],
                "content": row["content"],
                "metadata": meta,
            }
        )
    return out


def bm25_search(
    query: str,
    *,
    user_id: Optional[str] = None,
    collection: Optional[str] = None,
    top_k: int = 8,
) -> List[Dict[str, Any]]:
    """对指定集合做 BM25（或 overlap）检索。"""
    docs = load_chunks(user_id=user_id, collection=collection)  # 语料
    if not docs:
        return []  # 无库则空
    corpus = [_tokenize(d["content"]) for d in docs]  # 分词语料
    q = _tokenize(query)  # 查询分词
    if BM25Okapi is None:
        # 极简降级：词重叠计数
        scored = []
        qset = set(q)
        for doc, tokens in zip(docs, corpus):
            score = len(qset.intersection(tokens))  # 交集大小
            if score > 0:
                scored.append((score, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {**doc, "score": float(score), "retriever": "overlap"}
            for score, doc in scored[:top_k]
        ]

    bm25 = BM25Okapi(corpus)  # 建索引
    scores = bm25.get_scores(q)  # 打分
    ranked = sorted(enumerate(scores), key=lambda x: x[1], reverse=True)[:top_k]
    results = []
    for idx, score in ranked:
        if score <= 0:
            continue  # 丢掉零分
        results.append({**docs[idx], "score": float(score), "retriever": "bm25"})
    return results
