"""
Generation Job CRUD（SQLite）。

负责：合法 artifact 校验、同组冲突检测、建 Job、读写草稿与状态字段。
真正跑 LLM 在 job_runner；本模块只动 generation_jobs 表。
"""

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from db.database import get_connection

# 允许创建的产物类型（生成 + 优化）
VALID_ARTIFACTS = {
    "prd",
    "api-docs",
    "prompts",
    "optimize-prd",
    "optimize-api-docs",
    "optimize-prompts",
}

# 冲突组：同一 session 下同组不能同时有两个 running
# 例如正在生成 prd 时不能再开 optimize-prd
CONFLICT_GROUPS = {
    "prd": {"prd", "optimize-prd"},
    "optimize-prd": {"prd", "optimize-prd"},
    "api-docs": {"api-docs", "optimize-api-docs"},
    "optimize-api-docs": {"api-docs", "optimize-api-docs"},
    "prompts": {"prompts", "optimize-prompts"},
    "optimize-prompts": {"prompts", "optimize-prompts"},
}


def _now_iso() -> str:
    """UTC ISO 时间戳。"""
    return datetime.now(timezone.utc).isoformat()


def _row_to_job(row) -> Dict[str, Any]:
    """sqlite3.Row → 业务 dict；顺便解析 review/result JSON。"""
    review = json.loads(row["review_json"]) if row["review_json"] else None
    result = json.loads(row["result_json"]) if row["result_json"] else None
    keys = set(row.keys())
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "user_id": row["user_id"] if "user_id" in keys else None,
        "artifact": row["artifact"],
        "status": row["status"],
        "phase": row["phase"],
        "payload_json": row["payload_json"],
        "draft_content": row["draft_content"] or "",
        "previous_draft": row["previous_draft"] or "",
        "review_json": row["review_json"],
        "review": review,
        "result_json": row["result_json"],
        "result": result,
        "error": row["error"],
        "cancel_requested": int(row["cancel_requested"]) if "cancel_requested" in keys else 0,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class JobConflictError(Exception):
    """同组已有 running Job；携带已有 job_id 供 API 返回 409。"""

    def __init__(self, job_id: str):
        super().__init__("Job already running")
        self.job_id = job_id


def get_conflicting_running_job(session_id: str, artifact: str) -> Optional[Dict[str, Any]]:
    """查找与 artifact 冲突组内仍在 running 的任务。"""
    group = CONFLICT_GROUPS.get(artifact, {artifact})
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM generation_jobs
            WHERE session_id = ? AND status = 'running'
            ORDER BY created_at DESC
            """,
            (session_id,),
        ).fetchall()
    for row in rows:
        if row["artifact"] in group:
            return _row_to_job(row)
    return None


def get_running_job(session_id: str, artifact: str) -> Optional[Dict[str, Any]]:
    """精确匹配 session+artifact 的 running 任务（不看冲突组）。"""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM generation_jobs
            WHERE session_id = ? AND artifact = ? AND status = 'running'
            ORDER BY created_at DESC LIMIT 1
            """,
            (session_id, artifact),
        ).fetchone()
    return _row_to_job(row) if row else None


def create_job(
    session_id: str,
    artifact: str,
    payload: dict,
    *,
    user_id: Optional[str] = None,
) -> str:
    """
    插入 pending Job 并返回 job_id。
    若冲突组已有 running → JobConflictError。
    """
    if artifact not in VALID_ARTIFACTS:
        raise ValueError(f"Unsupported artifact: {artifact}")

    existing = get_conflicting_running_job(session_id, artifact)
    if existing:
        raise JobConflictError(existing["id"])

    job_id = str(uuid.uuid4())
    now = _now_iso()
    # PRD 管线有 writing/reviewing/rewriting；其它先标 generating
    if artifact == "prd":
        initial_phase = "writing"
    else:
        initial_phase = "generating"
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO generation_jobs (
                id, session_id, user_id, artifact, status, phase, payload_json,
                draft_content, previous_draft, review_json, result_json, error,
                cancel_requested, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'pending', ?, ?, '', '', NULL, NULL, NULL, 0, ?, ?)
            """,
            (
                job_id,
                session_id,
                user_id,
                artifact,
                initial_phase,
                json.dumps(payload, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
    return job_id


def get_job(job_id: str) -> Dict[str, Any]:
    """按 id 取 Job；不存在抛 KeyError。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM generation_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    if not row:
        raise KeyError(job_id)
    return _row_to_job(row)


def update_job(job_id: str, **fields) -> None:
    """部分字段更新（runner 改 status/phase/review_json 等）。"""
    if not fields:
        return
    fields["updated_at"] = _now_iso()
    columns = ", ".join(f"{key} = ?" for key in fields)
    values = list(fields.values()) + [job_id]
    with get_connection() as conn:
        conn.execute(
            f"UPDATE generation_jobs SET {columns} WHERE id = ?",
            values,
        )
        conn.commit()


def set_draft_content(job_id: str, content: str) -> None:
    """节流写入流式草稿正文，供断线重连 snapshot 使用。"""
    update_job(job_id, draft_content=content)


def request_cancel(job_id: str) -> Dict[str, Any]:
    """
    标记取消请求。取消 ≠ 断线：仅显式调用才会停止任务。
    已结束的任务返回当前状态，不报错。
    """
    job = get_job(job_id)
    if job["status"] in ("completed", "failed", "cancelled"):
        return job
    update_job(job_id, cancel_requested=1)
    return get_job(job_id)


def is_cancel_requested(job_id: str) -> bool:
    job = get_job(job_id)
    return bool(job.get("cancel_requested")) or job.get("status") == "cancelled"


def mark_cancelled(job_id: str, error: str = "用户取消") -> None:
    update_job(job_id, status="cancelled", phase="cancelled", error=error, cancel_requested=1)
