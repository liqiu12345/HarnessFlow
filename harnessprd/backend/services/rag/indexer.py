"""知识索引：上传立即入库；skills / 交付物分集合。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from db.database import get_connection
from services.rag.chunking import chunk_text
from services.rag.milvus_store import delete_vectors_for_upload, upsert_vectors

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILLS_DIR = REPO_ROOT / "skills"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def index_text(
    *,
    user_id: str,
    collection: str,
    text: str,
    filename: str = "",
    upload_id: Optional[str] = None,
    session_id: Optional[str] = None,
    extra_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    chunks = chunk_text(text)
    upload_id = upload_id or str(uuid.uuid4())
    now = _now()
    vector_items: List[Dict[str, Any]] = []

    with get_connection() as conn:
        # 确保 uploads 行存在（skills/system 也可）
        conn.execute(
            """
            INSERT OR IGNORE INTO knowledge_uploads
            (id, user_id, session_id, filename, content_type, byte_size, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'indexed', ?)
            """,
            (
                upload_id,
                user_id,
                session_id,
                filename or collection,
                "text/plain",
                len(text.encode("utf-8")),
                now,
            ),
        )
        # 重建该 upload 下同 collection 的 chunks
        conn.execute(
            "DELETE FROM knowledge_chunks WHERE upload_id = ? AND collection = ?",
            (upload_id, collection),
        )
        for idx, content in enumerate(chunks):
            chunk_id = str(uuid.uuid4())
            meta = {
                "title": filename or collection,
                "filename": filename,
                "source": collection,
                "chunk_index": idx,
                "upload_id": upload_id,
                **(extra_meta or {}),
            }
            conn.execute(
                """
                INSERT INTO knowledge_chunks
                (id, upload_id, user_id, collection, chunk_index, content, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk_id,
                    upload_id,
                    user_id,
                    collection,
                    idx,
                    content,
                    json.dumps(meta, ensure_ascii=False),
                    now,
                ),
            )
            vector_items.append(
                {
                    "id": chunk_id,
                    "content": content,
                    "collection": collection,
                    "user_id": user_id,
                    "upload_id": upload_id,
                    "metadata": meta,
                }
            )
        conn.commit()

    # 先清 Milvus 旧向量，再写入新块（SQLite 已重建）
    delete_vectors_for_upload(upload_id, collection=collection)
    vec_info = upsert_vectors(vector_items) if vector_items else {"indexed": 0, "milvus_degraded": True}
    return {
        "upload_id": upload_id,
        "chunk_count": len(chunks),
        "collection": collection,
        **vec_info,
    }


def index_skills(force: bool = False) -> Dict[str, Any]:
    if not SKILLS_DIR.exists():
        return {"indexed": 0, "reason": "skills dir missing"}
    total = 0
    for skill_dir in SKILLS_DIR.iterdir():
        if not skill_dir.is_dir():
            continue
        parts = []
        for name in ("skill.yaml", "instructions.md"):
            p = skill_dir / name
            if p.exists():
                parts.append(p.read_text(encoding="utf-8", errors="ignore"))
        ref = skill_dir / "references"
        if ref.exists():
            for f in ref.rglob("*"):
                if f.is_file() and f.suffix.lower() in (".md", ".json", ".yaml", ".yml", ".txt"):
                    parts.append(f.read_text(encoding="utf-8", errors="ignore"))
        blob = "\n\n".join(parts)
        if not blob.strip():
            continue
        info = index_text(
            user_id="system",
            collection="skills",
            text=blob,
            filename=skill_dir.name,
            upload_id=f"skill-{skill_dir.name}",
            extra_meta={"skill": skill_dir.name},
        )
        total += info.get("chunk_count", 0)
    return {"indexed_chunks": total, "collection": "skills"}


def index_delivery_content(
    *,
    user_id: str,
    session_id: str,
    doc_type: str,
    content: str,
    version_no: Optional[int] = None,
) -> Dict[str, Any]:
    return index_text(
        user_id=user_id,
        collection="deliveries",
        text=content,
        filename=f"{doc_type}-v{version_no or 0}",
        upload_id=f"delivery-{session_id}-{doc_type}",
        session_id=session_id,
        extra_meta={"doc_type": doc_type, "version_no": version_no, "session_id": session_id},
    )
