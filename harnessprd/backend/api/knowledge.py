"""用户知识库上传与检索 API（JWT 隔离）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from api.deps import get_current_user
from db.database import get_connection
from services.rag.indexer import index_skills, index_text
from services.rag.retriever import search_with_citations

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])

UPLOAD_ROOT = Path(__file__).resolve().parents[1] / "data" / "uploads"


class SearchResponse(BaseModel):
    results: List[Dict[str, Any]]
    citations: List[Dict[str, Any]]
    degradation: Dict[str, Any]


@router.post("/upload")
async def api_upload_knowledge(
    file: UploadFile = File(...),
    session_id: Optional[str] = Form(None),
    user=Depends(get_current_user),
):
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="空文件")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="ignore")
    if not text.strip():
        raise HTTPException(status_code=400, detail="无法解析文本内容")

    user_dir = UPLOAD_ROOT / user["id"]
    user_dir.mkdir(parents=True, exist_ok=True)
    dest = user_dir / (file.filename or "upload.txt")
    dest.write_bytes(raw)

    info = index_text(
        user_id=user["id"],
        collection="uploads",
        text=text,
        filename=file.filename or dest.name,
        session_id=session_id,
        extra_meta={"path": str(dest)},
    )
    return {"ok": True, **info}


@router.get("/list")
async def api_list_knowledge(user=Depends(get_current_user)):
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, filename, byte_size, status, created_at, session_id
            FROM knowledge_uploads
            WHERE user_id = ?
            ORDER BY created_at DESC
            """,
            (user["id"],),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/search", response_model=SearchResponse)
async def api_search_knowledge(
    q: str,
    collection: Optional[str] = None,
    user=Depends(get_current_user),
):
    if not q.strip():
        raise HTTPException(status_code=400, detail="q 不能为空")
    collections = [collection] if collection else None
    pack = search_with_citations(q, user_id=user["id"], collections=collections)
    return SearchResponse(
        results=pack["results"],
        citations=pack["citations"],
        degradation=pack.get("degradation") or {},
    )


@router.post("/reindex-skills")
async def api_reindex_skills(user=Depends(get_current_user)):
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="仅 admin 可重建 skills 索引")
    return index_skills(force=True)


class SaveMemoryRequest(BaseModel):
    text: str
    session_id: Optional[str] = None
    memory_type: str = "note"


@router.get("/memory/status")
async def api_memory_status(user=Depends(get_current_user)):
    """Milvus 记忆库探活（remote / lite）。"""
    from services.rag.milvus_memory import milvus_memory_status

    return milvus_memory_status()


@router.post("/memory")
async def api_save_memory(body: SaveMemoryRequest, user=Depends(get_current_user)):
    """把记忆真实写入 Milvus（供 UI / Agent / MCP 共用）。"""
    from services.rag.milvus_memory import save_memory

    text = (body.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="记忆内容为空")
    try:
        info = save_memory(
            text,
            user_id=user["id"],
            session_id=body.session_id or "",
            memory_type=body.memory_type or "note",
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Milvus 记忆写入失败: {exc}") from exc
    return {"ok": True, **info}


@router.get("/memory/search")
async def api_search_memory(
    q: str,
    session_id: Optional[str] = None,
    top_k: int = 5,
    user=Depends(get_current_user),
):
    """向量检索本用户 Milvus 记忆。"""
    from services.rag.milvus_memory import search_memory

    if not (q or "").strip():
        raise HTTPException(status_code=400, detail="q 不能为空")
    try:
        pack = search_memory(
            q,
            user_id=user["id"],
            session_id=session_id,
            top_k=top_k,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Milvus 记忆检索失败: {exc}") from exc
    return pack


class DreamRequest(BaseModel):
    session_id: Optional[str] = None
    limit: int = 20


@router.post("/memory/dream")
async def api_dream_memories(body: DreamRequest, user=Depends(get_current_user)):
    """
    V3 Dreaming 离线反思：拉取近期记忆 → 压缩洞察 → 写回 memory_type=dream。
    不阻塞主生成热路径。
    """
    from services.dreaming import run_dreaming

    try:
        result = await run_dreaming(
            user_id=user["id"],
            session_id=body.session_id or "",
            limit=max(1, min(int(body.limit or 20), 50)),
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Dreaming 失败: {exc}") from exc
    if not result.get("ok"):
        raise HTTPException(status_code=503, detail=result.get("error") or "Dreaming 失败")
    return result
