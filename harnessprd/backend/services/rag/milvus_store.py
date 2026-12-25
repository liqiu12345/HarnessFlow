"""
业务知识库 RAG 的 Milvus 向量层（uploads / skills / deliveries）。

默认使用本机 Milvus Lite（backend/data/milvus_rag.db），不连接 Docker 远程。
SQLite 仍存 chunk 正文（权威）；本模块只存派生向量索引。

MILVUS_PREFER_LITE=false 时才尝试 MILVUS_URI 远程；Lite/远程都失败则降级到
进程内 _vector_cache，主检索靠 BM25 + 本地向量，不挡主流程。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import settings
from services.rag.embeddings import DIM, cosine, embed_query, embed_texts

logger = logging.getLogger(__name__)

COLLECTION = "harnessprd_knowledge_chunks"
_LITE_PATH = Path(__file__).resolve().parents[2] / "data" / "milvus_rag.db"

# 进程内兜底缓存：Lite 不可用或同进程加速
_vector_cache: Dict[str, Dict[str, Any]] = {}
_client = None
_mode: str = "uninitialized"  # lite | remote | cache | failed | uninitialized


def reset_client() -> None:
    """测试 / 连接僵死时重置单例。"""
    global _client, _mode
    _client = None
    _mode = "uninitialized"


def _prefer_lite() -> bool:
    return bool(getattr(settings, "milvus_prefer_lite", True))


def _ensure_client():
    """懒加载：默认只开 Lite；prefer_lite=false 时先 remote 再 Lite。"""
    global _client, _mode
    if _client is not None:
        try:
            _client.list_collections()
            return _client
        except Exception:
            logger.warning("Milvus RAG client stale, reconnecting")
            reset_client()

    if not settings.milvus_enabled:
        _mode = "failed"
        raise RuntimeError("MILVUS_ENABLED=false")

    from pymilvus import MilvusClient

    errors: List[str] = []

    def _try_lite() -> bool:
        global _client, _mode
        try:
            _LITE_PATH.parent.mkdir(parents=True, exist_ok=True)
            client = MilvusClient(uri=str(_LITE_PATH))
            client.list_collections()
            _client = client
            _mode = "lite"
            logger.info("Milvus RAG connected Lite path=%s", _LITE_PATH)
            return True
        except Exception as exc:
            errors.append(f"lite={exc}")
            logger.warning("Milvus Lite unavailable for RAG: %s", exc)
            return False

    def _try_remote() -> bool:
        global _client, _mode
        uri = (settings.milvus_uri or "").strip()
        if not uri or not uri.startswith(("http://", "https://", "tcp://")):
            return False
        try:
            client = MilvusClient(uri=uri)
            client.list_collections()
            _client = client
            _mode = "remote"
            logger.info("Milvus RAG connected remote uri=%s", uri)
            return True
        except Exception as exc:
            errors.append(f"remote={exc}")
            logger.warning("Milvus remote unavailable for RAG: %s", exc)
            return False

    ok = False
    if _prefer_lite():
        ok = _try_lite()
        if not ok:
            ok = _try_remote()
    else:
        ok = _try_remote()
        if not ok:
            ok = _try_lite()

    if not ok or _client is None:
        _mode = "failed"
        raise RuntimeError(
            "Milvus RAG connect failed: " + ("; ".join(errors) or "unknown")
        )

    _ensure_collection(_client)
    return _client


def _load_collection(client) -> None:
    try:
        client.load_collection(COLLECTION)
    except Exception as exc:
        logger.debug("load_collection skip/fail: %s", exc)


def _ensure_collection(client) -> None:
    from pymilvus import DataType

    if not client.has_collection(COLLECTION):
        schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
        schema.add_field(field_name="id", datatype=DataType.VARCHAR, is_primary=True, max_length=64)
        schema.add_field(field_name="user_id", datatype=DataType.VARCHAR, max_length=64)
        schema.add_field(field_name="collection", datatype=DataType.VARCHAR, max_length=64)
        schema.add_field(field_name="upload_id", datatype=DataType.VARCHAR, max_length=64)
        schema.add_field(field_name="content", datatype=DataType.VARCHAR, max_length=8192)
        schema.add_field(field_name="metadata_json", datatype=DataType.VARCHAR, max_length=4096)
        schema.add_field(field_name="embedding", datatype=DataType.FLOAT_VECTOR, dim=DIM)
        index_params = client.prepare_index_params()
        index_params.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
        client.create_collection(
            collection_name=COLLECTION, schema=schema, index_params=index_params
        )
    _load_collection(client)


def milvus_available() -> bool:
    """Lite（或远程）是否可用；失败则后续走 cache/BM25 降级。"""
    if not settings.milvus_enabled:
        return False
    if _mode in ("lite", "remote") and _client is not None:
        return True
    try:
        _ensure_client()
        return True
    except Exception as exc:
        logger.warning("Milvus RAG unavailable, degrade to BM25/cache: %s", exc)
        return False


def delete_vectors_for_upload(upload_id: str, *, collection: Optional[str] = None) -> int:
    """按 upload_id 删除旧向量（重新索引前调用，避免幽灵块）。"""
    uid = (upload_id or "").strip()
    if not uid:
        return 0

    # 清进程缓存
    drop_ids = [
        cid
        for cid, item in list(_vector_cache.items())
        if item.get("upload_id") == uid
        and (not collection or item.get("collection") == collection)
    ]
    for cid in drop_ids:
        _vector_cache.pop(cid, None)

    if not milvus_available():
        return len(drop_ids)

    try:
        client = _ensure_client()
        filt = f'upload_id == "{uid}"'
        if collection:
            filt = f'{filt} and collection == "{collection}"'
        client.delete(collection_name=COLLECTION, filter=filt)
        _load_collection(client)
        return len(drop_ids)
    except Exception as exc:
        logger.warning("delete_vectors_for_upload failed upload_id=%s: %s", uid, exc)
        return len(drop_ids)


def upsert_vectors(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    写入向量。items: {id, content, collection, user_id?, upload_id?, metadata}

    优先写入 Milvus Lite Collection；同时写入进程缓存作降级。
    """
    global _mode
    if not items:
        return {"indexed": 0, "milvus_degraded": True, "mode": _mode}

    vectors = embed_texts([it.get("content") or "" for it in items])
    rows: List[Dict[str, Any]] = []
    for it, vec in zip(items, vectors):
        content = (it.get("content") or "")[:8000]
        meta = it.get("metadata") or {}
        meta_json = json.dumps(meta, ensure_ascii=False)[:4000]
        upload_id = str(it.get("upload_id") or meta.get("upload_id") or "")
        entry = {
            "id": it["id"],
            "content": content,
            "collection": it.get("collection") or "uploads",
            "user_id": it.get("user_id") or "system",
            "upload_id": upload_id,
            "metadata": meta,
            "vector": vec,
        }
        _vector_cache[it["id"]] = entry
        rows.append(
            {
                "id": it["id"],
                "user_id": entry["user_id"],
                "collection": entry["collection"],
                "upload_id": upload_id,
                "content": content,
                "metadata_json": meta_json,
                "embedding": vec,
            }
        )

    degraded = True
    mode = _mode
    try:
        client = _ensure_client()
        # Lite 对 upsert/AllocTimestamp 偶发不稳：重建索引已 delete，用 insert 更稳
        try:
            client.insert(collection_name=COLLECTION, data=rows)
        except Exception:
            client.upsert(collection_name=COLLECTION, data=rows)
        _load_collection(client)
        degraded = False
        mode = _mode
    except Exception as exc:
        logger.warning("Milvus RAG write failed, using process cache only: %s", exc)
        _mode = "cache" if _vector_cache else "failed"
        mode = _mode

    return {
        "indexed": len(items),
        "milvus_degraded": degraded,
        "mode": mode,
        "collection": COLLECTION,
    }


def _search_cache(
    query: str,
    *,
    collection: Optional[str] = None,
    top_k: int = 8,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    qv = embed_query(query)
    scored = []
    for item in _vector_cache.values():
        if collection and item.get("collection") != collection:
            continue
        if user_id and item.get("user_id") not in (user_id, "system", None):
            continue
        score = cosine(qv, item.get("vector") or [])
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, item in scored[:top_k]:
        out.append(
            {
                "id": item["id"],
                "content": item.get("content") or "",
                "collection": item.get("collection"),
                "metadata": item.get("metadata") or {},
                "score": float(score),
                "retriever": "vector",
                "milvus_degraded": True,
                "mode": "cache",
            }
        )
    return out


def vector_search(
    query: str,
    *,
    collection: Optional[str] = None,
    top_k: int = 8,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """向量检索：优先 Lite/远程 Collection，失败回退进程缓存。"""
    q = (query or "").strip()
    if not q:
        return []

    if milvus_available():
        try:
            client = _ensure_client()
            _load_collection(client)
            qv = embed_query(q)
            filt_parts: List[str] = []
            if collection:
                filt_parts.append(f'collection == "{collection}"')
            if user_id:
                # 本人块 + system 公共块（skills）
                filt_parts.append(f'(user_id == "{user_id}" or user_id == "system")')
            kwargs: Dict[str, Any] = {
                "collection_name": COLLECTION,
                "data": [qv],
                "limit": max(1, int(top_k)),
                "output_fields": [
                    "id",
                    "user_id",
                    "collection",
                    "upload_id",
                    "content",
                    "metadata_json",
                ],
            }
            if filt_parts:
                kwargs["filter"] = " and ".join(filt_parts)
            raw = client.search(**kwargs)
            hits = raw[0] if raw else []
            out: List[Dict[str, Any]] = []
            for hit in hits:
                entity = hit.get("entity") or hit
                meta_raw = entity.get("metadata_json") or "{}"
                try:
                    meta = json.loads(meta_raw) if isinstance(meta_raw, str) else (meta_raw or {})
                except json.JSONDecodeError:
                    meta = {}
                score = hit.get("distance") if "distance" in hit else hit.get("score")
                out.append(
                    {
                        "id": entity.get("id") or hit.get("id"),
                        "content": entity.get("content") or "",
                        "collection": entity.get("collection"),
                        "metadata": meta,
                        "score": float(score) if score is not None else 0.0,
                        "retriever": "vector",
                        "milvus_degraded": False,
                        "mode": _mode,
                    }
                )
            return out
        except Exception as exc:
            logger.warning("Milvus RAG search failed, fallback cache: %s", exc)

    return _search_cache(query, collection=collection, top_k=top_k, user_id=user_id)


def status() -> Dict[str, Any]:
    """配置树 / run_summary 用的状态快照。"""
    available = milvus_available()
    return {
        "enabled": settings.milvus_enabled,
        "available": available,
        "prefer_lite": _prefer_lite(),
        "mode": _mode if _mode != "uninitialized" else ("lite" if available else "failed"),
        "collection": COLLECTION,
        "collection_io": available and _mode in ("lite", "remote"),
        "cached_vectors": len(_vector_cache),
        "lite_path": str(_LITE_PATH),
        "uri": settings.milvus_uri,
        "dim": DIM,
        "note": "business RAG uses Milvus Lite Collection by default; SQLite remains authoritative for chunks",
    }
