"""业务 RAG → Milvus Lite Collection 写入 / 检索冒烟。"""

from __future__ import annotations

import uuid

import pytest

from core.config import settings
from services.rag import milvus_store
from services.rag.indexer import index_text
from services.rag.retriever import hybrid_search


@pytest.fixture(autouse=True)
def _lite_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "milvus_enabled", True)
    monkeypatch.setattr(settings, "milvus_prefer_lite", True)
    # 测试用独立 Lite 文件，避免污染开发库
    lite = tmp_path / "milvus_rag_test.db"
    monkeypatch.setattr(milvus_store, "_LITE_PATH", lite)
    milvus_store.reset_client()
    milvus_store._vector_cache.clear()
    yield
    milvus_store.reset_client()
    milvus_store._vector_cache.clear()


def test_upsert_and_search_via_lite():
    if not milvus_store.milvus_available():
        pytest.skip("Milvus Lite 不可用（未安装 pymilvus/milvus-lite）")

    cid = str(uuid.uuid4())
    info = milvus_store.upsert_vectors(
        [
            {
                "id": cid,
                "content": "HarnessPRD 使用 Milvus Lite 做业务知识库向量检索",
                "collection": "uploads",
                "user_id": "u-test",
                "upload_id": "up-1",
                "metadata": {"title": "lite-smoke", "source": "uploads"},
            }
        ]
    )
    assert info["indexed"] == 1
    assert info["milvus_degraded"] is False
    assert info["mode"] == "lite"

    hits = milvus_store.vector_search(
        "Milvus Lite 向量检索",
        user_id="u-test",
        collection="uploads",
        top_k=3,
    )
    assert hits
    assert hits[0]["id"] == cid
    assert hits[0]["milvus_degraded"] is False
    assert hits[0]["mode"] == "lite"

    st = milvus_store.status()
    assert st["collection_io"] is True
    assert st["prefer_lite"] is True
    assert st["mode"] == "lite"


def test_index_text_writes_lite_and_hybrid():
    if not milvus_store.milvus_available():
        pytest.skip("Milvus Lite 不可用（未安装 pymilvus/milvus-lite）")

    pack = index_text(
        user_id="u-test",
        collection="uploads",
        text="上传知识库后应立即进入 Milvus Lite 向量集合以便语义召回。",
        filename="kb.txt",
        upload_id=f"up-{uuid.uuid4()}",
    )
    assert pack["chunk_count"] >= 1
    assert pack.get("milvus_degraded") is False
    assert pack.get("mode") == "lite"

    fused = hybrid_search(
        "语义召回 Milvus Lite",
        user_id="u-test",
        collection="uploads",
        top_k=5,
    )
    assert fused["results"]
    assert fused["degradation"]["milvus_degraded"] is False
    assert fused["degradation"]["vector_hits"] >= 1
