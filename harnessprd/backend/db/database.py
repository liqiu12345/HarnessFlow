"""
SQLite 数据库连接与表初始化。

库文件：backend/data/sessions.db
核心表：
- users：JWT 多用户
- project_sessions：方案元数据 + session_data JSON 镜像（含 user_id）
- generation_jobs：异步生成任务与草稿/评审
- documents：每个 session×doc_type 一个文档槽位
- document_versions：文档版本链与 metadata
- knowledge_uploads / knowledge_chunks：用户上传知识库（Phase 3）

init_db 在应用启动时调用；并把上次进程残留的 running Job 标为 failed。
"""

from contextlib import contextmanager  # 提供 with get_connection() 语法
from pathlib import Path

import sqlite3

# backend/data/（本文件在 db/，parents[1] = backend/）
DB_DIR = Path(__file__).resolve().parents[1] / "data"
DB_PATH = DB_DIR / "sessions.db"

# ---------- 用户表 ----------
_CREATE_USERS_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    created_at TEXT NOT NULL
)
"""

# ---------- 方案表：前端防抖保存的完整会话快照 ----------
_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS project_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    title TEXT NOT NULL,
    entry_mode TEXT,
    current_stage TEXT,
    status TEXT,
    session_data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# ---------- 生成任务表：JobRunner 读写 status/phase/draft ----------
_CREATE_GENERATION_JOBS_SQL = """
CREATE TABLE IF NOT EXISTS generation_jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    user_id TEXT,
    artifact TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    draft_content TEXT DEFAULT '',
    previous_draft TEXT DEFAULT '',
    review_json TEXT,
    result_json TEXT,
    error TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_CREATE_KNOWLEDGE_UPLOADS_SQL = """
CREATE TABLE IF NOT EXISTS knowledge_uploads (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    session_id TEXT,
    filename TEXT NOT NULL,
    content_type TEXT,
    byte_size INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'indexed',
    created_at TEXT NOT NULL
)
"""

_CREATE_KNOWLEDGE_CHUNKS_SQL = """
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id TEXT PRIMARY KEY,
    upload_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    collection TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    metadata_json TEXT,
    created_at TEXT NOT NULL
)
"""

# 按方案查进行中的任务（冲突检测 / 列表）
_CREATE_GENERATION_JOBS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_generation_jobs_session ON generation_jobs(session_id)
"""

# ---------- 文档槽位：同一 session 下 prd / api_docs / prompts 各一条 ----------
_CREATE_DOCUMENTS_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    current_version_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(session_id, doc_type)
)
"""

# ---------- 版本链：每次 Job 完成或人工 checkpoint 追加一版 ----------
_CREATE_DOCUMENT_VERSIONS_SQL = """
CREATE TABLE IF NOT EXISTS document_versions (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL,
    source_job_id TEXT,
    parent_version_id TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(document_id, version_no)
)
"""

_CREATE_DOCUMENTS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_documents_session ON documents(session_id)
"""

_CREATE_DOCUMENT_VERSIONS_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_document_versions_document ON document_versions(document_id)
"""


def _now_iso() -> str:
    """UTC ISO8601 时间戳，写入 updated_at 等字段。"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {row["name"] for row in rows}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl_type: str) -> None:
    cols = _table_columns(conn, table)
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")


def init_db() -> None:
    """
    确保目录与表存在；迁移 user_id 等列；并将仍标记为 running 的 Job 置 failed。

    原因：uvicorn --reload 或进程被杀时，内存中的 JobRunner 已消失，
    若不清理，前端会一直以为任务在跑。
    """
    DB_DIR.mkdir(parents=True, exist_ok=True)
    with get_connection() as conn:
        conn.execute(_CREATE_USERS_SQL)
        conn.execute(_CREATE_TABLE_SQL)
        conn.execute(_CREATE_GENERATION_JOBS_SQL)
        conn.execute(_CREATE_GENERATION_JOBS_INDEX_SQL)
        conn.execute(_CREATE_DOCUMENTS_SQL)
        conn.execute(_CREATE_DOCUMENT_VERSIONS_SQL)
        conn.execute(_CREATE_DOCUMENTS_INDEX_SQL)
        conn.execute(_CREATE_DOCUMENT_VERSIONS_INDEX_SQL)
        conn.execute(_CREATE_KNOWLEDGE_UPLOADS_SQL)
        conn.execute(_CREATE_KNOWLEDGE_CHUNKS_SQL)
        # 兼容旧库：先补列，再建依赖这些列的索引
        _ensure_column(conn, "project_sessions", "user_id", "TEXT")
        _ensure_column(conn, "generation_jobs", "user_id", "TEXT")
        _ensure_column(conn, "generation_jobs", "cancel_requested", "INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_sessions_user ON project_sessions(user_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_user ON knowledge_chunks(user_id)"
        )
        # 启动清理：僵死 running → failed
        conn.execute(
            """
            UPDATE generation_jobs
            SET status = 'failed',
                error = COALESCE(error, '服务重启，任务中断'),
                updated_at = ?
            WHERE status = 'running'
            """,
            (_now_iso(),),
        )
        conn.commit()

    # 种子用户（无用户时创建 admin / member）
    from services.auth_service import ensure_seed_users

    ensure_seed_users()


@contextmanager
def get_connection():
    """
    打开 SQLite 连接；Row 工厂让结果可用列名访问。

    用法：
        with get_connection() as conn:
            conn.execute(...)
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # row["id"] 而不是 row[0]
    try:
        yield conn
    finally:
        conn.close()
