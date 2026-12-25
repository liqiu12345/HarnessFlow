"""
真·Milvus 记忆库（Agent 记忆集合）。

默认使用本机 Milvus Lite（backend/data/milvus_memory.db），不连 Docker。
MILVUS_PREFER_LITE=false 时才优先远程 MILVUS_URI，失败再回退 Lite。
集合名：harnessprd_agent_memory
业务知识库向量见 milvus_store（Lite：milvus_rag.db）。
"""

from __future__ import annotations  # 推迟注解求值

import logging  # 连接失败 / 降级日志
import time  # created_at 时间戳
import uuid  # 记忆主键
from pathlib import Path  # Lite 文件路径
from typing import Any, Dict, List, Optional  # 返回与过滤类型

from core.config import settings  # milvus_enabled / milvus_uri
from services.rag.embeddings import DIM, embed_query, embed_texts  # 向量维度与编码

logger = logging.getLogger(__name__)  # 本模块日志器

COLLECTION = "harnessprd_agent_memory"  # 固定集合名，跨进程一致
# Lite 落盘路径：backend/data/milvus_memory.db
_LITE_PATH = Path(__file__).resolve().parents[2] / "data" / "milvus_memory.db"

_client = None  # 进程内单例客户端
_mode: str = "uninitialized"  # remote | lite | failed | uninitialized


def reset_client() -> None:
    """进程内重置（Lite 子进程被杀或连接僵死后可重建）。"""
    global _client, _mode  # 修改模块级单例
    _client = None  # 丢弃旧客户端
    _mode = "uninitialized"  # 下次 _ensure_client 重新探测


def _prefer_lite() -> bool:
    return bool(getattr(settings, "milvus_prefer_lite", True))


def _ensure_client():
    """懒加载：默认只开 Lite；prefer_lite=false 时先 remote 再 Lite。"""
    global _client, _mode
    if _client is not None:  # 已有客户端则探活复用
        try:
            _client.list_collections()  # 轻量探活
            return _client  # 仍可用
        except Exception:
            logger.warning("Milvus client stale, reconnecting")  # 连接过期
            reset_client()  # 清空后重建
    if not settings.milvus_enabled:  # 配置显式关闭
        _mode = "failed"
        raise RuntimeError("MILVUS_ENABLED=false")

    from pymilvus import MilvusClient  # 延迟导入，缺包时错误更清晰

    errors: list[str] = []

    def _try_lite() -> bool:
        global _client, _mode
        try:
            _LITE_PATH.parent.mkdir(parents=True, exist_ok=True)
            client = MilvusClient(uri=str(_LITE_PATH))
            client.list_collections()
            _client = client
            _mode = "lite"
            logger.info("Milvus memory connected Lite path=%s", _LITE_PATH)
            return True
        except Exception as exc:
            errors.append(f"lite={exc}")
            logger.warning("Milvus Lite unavailable for memory: %s", exc)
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
            logger.info("Milvus memory connected remote uri=%s", uri)
            return True
        except Exception as exc:
            errors.append(f"remote={exc}")
            logger.warning("Milvus remote unavailable for memory: %s", exc)
            return False

    ok = _try_lite() if _prefer_lite() else _try_remote()
    if not ok:
        ok = _try_remote() if _prefer_lite() else _try_lite()

    if not ok or _client is None:
        _mode = "failed"
        _client = None
        raise RuntimeError(
            "Milvus memory connect failed: " + ("; ".join(errors) or "unknown")
        )

    _ensure_collection(_client)  # 保证集合与索引存在
    return _client


def _load_collection(client) -> None:
    """检索 / upsert 后确保 collection 已 load（否则 search 会报 released）。"""
    try:
        client.load_collection(COLLECTION)  # 加载到可查询状态
    except Exception as exc:
        # 已加载，或某版 Lite 无此 API → 忽略
        logger.debug("load_collection skip/fail: %s", exc)


def _ensure_collection(client) -> None:
    """若集合不存在则创建 schema + 向量索引。"""
    from pymilvus import DataType  # 字段类型枚举

    if not client.has_collection(COLLECTION):  # 不存在才建
        schema = client.create_schema(auto_id=False, enable_dynamic_field=True)  # 主键自管
        schema.add_field(field_name="id", datatype=DataType.VARCHAR, is_primary=True, max_length=64)
        schema.add_field(field_name="user_id", datatype=DataType.VARCHAR, max_length=64)  # 用户隔离
        schema.add_field(field_name="session_id", datatype=DataType.VARCHAR, max_length=64)  # 方案维度
        schema.add_field(field_name="memory_type", datatype=DataType.VARCHAR, max_length=64)  # note/decision…
        schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=8192)  # 正文
        schema.add_field(field_name="created_at", datatype=DataType.FLOAT)  # 写入时间
        schema.add_field(field_name="embedding", datatype=DataType.FLOAT_VECTOR, dim=DIM)  # 向量
        index_params = client.prepare_index_params()  # 索引参数容器
        # 余弦相似度 + AUTOINDEX，适合通用检索
        index_params.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
        client.create_collection(
            collection_name=COLLECTION, schema=schema, index_params=index_params
        )
    _load_collection(client)  # 建完或已存在都 load 一次


def milvus_memory_status() -> Dict[str, Any]:
    """配置树 / run_summary 用的探活结果。"""
    try:
        _ensure_client()  # 触发连接与建表
        return {"ok": True, "mode": _mode, "collection": COLLECTION, "dim": DIM}
    except Exception as exc:
        return {"ok": False, "mode": _mode, "error": str(exc)}


def save_memory(
    text: str,
    *,
    user_id: str = "system",
    session_id: str = "",
    memory_type: str = "note",
) -> Dict[str, Any]:
    """把一条记忆真实 upsert 进 Milvus。"""
    content = (text or "").strip()  # 去空白
    if not content:
        raise ValueError("记忆内容为空")
    if len(content) > 8000:
        content = content[:8000]  # 不超过 VARCHAR 上限留余量
    client = _ensure_client()  # 拿客户端
    mem_id = str(uuid.uuid4())  # 主键
    vec = embed_texts([content])[0]  # 正文 → 向量
    row = {
        "id": mem_id,
        "user_id": user_id or "system",
        "session_id": session_id or "",
        "memory_type": memory_type or "note",
        "text": content,
        "created_at": float(time.time()),
        "embedding": vec,
    }
    client.upsert(collection_name=COLLECTION, data=[row])  # 真写入
    _load_collection(client)  # upsert 后确保可搜
    return {
        "id": mem_id,
        "mode": _mode,
        "collection": COLLECTION,
        "memory_type": memory_type,
        "chars": len(content),
    }


def search_memory(
    query: str,
    *,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """向量检索记忆（真 search）。"""
    q = (query or "").strip()
    if not q:
        return {"results": [], "mode": _mode}  # 空查询直接空结果
    client = _ensure_client()
    _load_collection(client)  # search 前必须 load
    qv = embed_query(q)  # 查询向量
    # 过滤：同用户；可选同 session
    filt_parts = []
    if user_id:
        filt_parts.append(f'user_id == "{user_id}"')
    if session_id:
        filt_parts.append(f'session_id == "{session_id}"')
    filt = " and ".join(filt_parts) if filt_parts else None
    kwargs: Dict[str, Any] = {
        "collection_name": COLLECTION,
        "data": [qv],  # 批量接口，单查询也包一层 list
        "limit": max(1, int(top_k)),
        "output_fields": ["id", "user_id", "session_id", "memory_type", "text", "created_at"],
    }
    if filt:
        kwargs["filter"] = filt  # 标量过滤
    raw = client.search(**kwargs)  # 真检索
    hits = raw[0] if raw else []  # 取第一个 query 的命中列表
    results = []
    for hit in hits:
        entity = hit.get("entity") or hit  # 兼容不同返回形态
        results.append(
            {
                "id": entity.get("id") or hit.get("id"),
                "text": entity.get("text") or "",
                "memory_type": entity.get("memory_type"),
                "session_id": entity.get("session_id"),
                # distance / score 字段名因版本而异
                "score": hit.get("distance") if "distance" in hit else hit.get("score"),
                "created_at": entity.get("created_at"),
            }
        )
    return {"results": results, "mode": _mode, "collection": COLLECTION}


def list_recent_memories(
    *,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    limit: int = 20,
    exclude_types: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    拉取近期记忆（Dreaming 用）。优先 query 扫表；失败则用宽检索兜底。
    """
    exclude = set(exclude_types or ["dream"])
    try:
        client = _ensure_client()
        _load_collection(client)
        filt_parts = []
        if user_id:
            filt_parts.append(f'user_id == "{user_id}"')
        if session_id:
            filt_parts.append(f'session_id == "{session_id}"')
        filt = " and ".join(filt_parts) if filt_parts else None
        rows: List[Dict[str, Any]] = []
        try:
            # MilvusClient.query
            kwargs: Dict[str, Any] = {
                "collection_name": COLLECTION,
                "output_fields": [
                    "id",
                    "user_id",
                    "session_id",
                    "memory_type",
                    "text",
                    "created_at",
                ],
                "limit": max(1, min(int(limit) * 3, 100)),
            }
            if filt:
                kwargs["filter"] = filt
            else:
                kwargs["filter"] = 'user_id != ""'  # 某些版本 query 需要 filter
            raw = client.query(**kwargs)
            for entity in raw or []:
                mt = entity.get("memory_type") or "note"
                if mt in exclude:
                    continue
                rows.append(
                    {
                        "id": entity.get("id"),
                        "text": entity.get("text") or "",
                        "memory_type": mt,
                        "session_id": entity.get("session_id"),
                        "created_at": entity.get("created_at"),
                    }
                )
        except Exception as qexc:
            logger.warning("list_recent_memories query failed, fallback search: %s", qexc)
            pack = search_memory(
                "产品 决策 偏好 风险 记忆",
                user_id=user_id,
                session_id=session_id,
                top_k=max(1, int(limit)),
            )
            for r in pack.get("results") or []:
                mt = r.get("memory_type") or "note"
                if mt in exclude:
                    continue
                rows.append(r)
        rows.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
        return {"results": rows[: max(1, int(limit))], "mode": _mode, "collection": COLLECTION}
    except Exception as exc:
        return {"results": [], "mode": _mode, "error": str(exc)}
