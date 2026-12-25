"""
用户认证：注册 / 登录 / JWT 签发与校验（V2 完整版）。

角色：
- admin：可列全部用户（最小差异演示）
- member：仅访问自己的方案与任务

密码用 PBKDF2-HMAC-SHA256，避免 Windows 上 bcrypt 编译问题。
"""

from __future__ import annotations  # 推迟注解

import hashlib  # PBKDF2
import hmac  # 常量时间比较
import secrets  # 安全随机盐
import uuid  # 用户 id
from datetime import datetime, timedelta, timezone  # JWT 过期
from typing import Any, Dict, List, Optional  # 类型

import jwt  # PyJWT

from core.config import settings  # jwt_secret / 种子账号
from db.database import get_connection  # SQLite

PBKDF2_ITERATIONS = 120_000  # 迭代次数，抗暴力
TOKEN_ALG = "HS256"  # JWT 算法
VALID_ROLES = {"admin", "member"}  # 允许的角色集合


class AuthError(Exception):
    """鉴权业务错误（用户名冲突、密码错误等）。"""

    def __init__(self, message: str, code: str = "auth_error"):
        super().__init__(message)
        self.message = message  # 给 API 的中文说明
        self.code = code  # 机器可读错误码


def _now_iso() -> str:
    """UTC ISO8601 时间戳。"""
    return datetime.now(timezone.utc).isoformat()


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    """返回 salt$hashhex 存储格式。"""
    salt_bytes = bytes.fromhex(salt) if salt else secrets.token_bytes(16)  # 已有盐或新盐
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt_bytes,
        PBKDF2_ITERATIONS,
    )
    return f"{salt_bytes.hex()}${digest.hex()}"  # 可逆拆出盐以便校验


def verify_password(password: str, stored: str) -> bool:
    """校验明文密码是否匹配存储哈希。"""
    try:
        salt_hex, _ = stored.split("$", 1)  # 取出盐
    except ValueError:
        return False  # 格式坏了
    candidate = _hash_password(password, salt=salt_hex)  # 同盐重算
    return hmac.compare_digest(candidate, stored)  # 防时序攻击


def create_access_token(user: Dict[str, Any]) -> str:
    """签发 JWT：sub=user_id，含 role / username / exp。"""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {
        "sub": user["id"],  # 标准 subject
        "username": user["username"],
        "role": user["role"],
        "exp": expire,  # 过期时间
        "iat": datetime.now(timezone.utc),  # 签发时间
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=TOKEN_ALG)


def decode_access_token(token: str) -> Dict[str, Any]:
    """校验并解码 JWT；过期/伪造抛 AuthError。"""
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[TOKEN_ALG])
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("登录已过期，请重新登录", code="token_expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("无效的登录凭证", code="token_invalid") from exc


def _row_to_user(row) -> Dict[str, Any]:
    """sqlite Row → 对外用户字典（不含密码）。"""
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    """按 id 查用户。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, username, role, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return _row_to_user(row) if row else None


def get_user_by_username(username: str) -> Optional[Dict[str, Any]]:
    """按用户名查用户（含 password_hash 供登录）。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, username, role, password_hash, created_at FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    if not row:
        return None
    user = _row_to_user(row)
    user["password_hash"] = row["password_hash"]  # 仅内部使用
    return user


def register_user(username: str, password: str, role: str = "member") -> Dict[str, Any]:
    """注册新用户；默认 member。"""
    username = (username or "").strip()
    if len(username) < 2:
        raise AuthError("用户名至少 2 个字符")
    if len(password or "") < 6:
        raise AuthError("密码至少 6 个字符")
    if role not in VALID_ROLES:
        raise AuthError("无效角色")
    if get_user_by_username(username):
        raise AuthError("用户名已存在", code="username_taken")

    user_id = str(uuid.uuid4())
    now = _now_iso()
    password_hash = _hash_password(password)
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, username, password_hash, role, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, username, password_hash, role, now),
        )
        conn.commit()
    return {"id": user_id, "username": username, "role": role, "created_at": now}


def authenticate_user(username: str, password: str) -> Dict[str, Any]:
    """校验用户名密码；失败统一文案防枚举。"""
    user = get_user_by_username(username.strip())
    if not user or not verify_password(password, user["password_hash"]):
        raise AuthError("用户名或密码错误", code="bad_credentials")
    return {k: user[k] for k in ("id", "username", "role", "created_at")}


def list_users() -> List[Dict[str, Any]]:
    """列出全部用户（admin API 用）。"""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, username, role, created_at FROM users ORDER BY created_at ASC"
        ).fetchall()
    return [_row_to_user(row) for row in rows]


def ensure_seed_users() -> None:
    """启动时若无用户，创建演示 admin / member。"""
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    if count > 0:
        return  # 已有用户不重复种
    register_user(settings.seed_admin_username, settings.seed_admin_password, role="admin")
    register_user(settings.seed_member_username, settings.seed_member_password, role="member")
