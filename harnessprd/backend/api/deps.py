"""
FastAPI 依赖：当前登录用户、方案归属校验。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from services.auth_service import AuthError, decode_access_token, get_user_by_id
from services.session_service import get_session_owner_id

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> Dict[str, Any]:
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=401, detail="未登录")
    try:
        payload = decode_access_token(credentials.credentials)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="无效的登录凭证")
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    return user


async def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> Optional[Dict[str, Any]]:
    if credentials is None or not credentials.credentials:
        return None
    try:
        return await get_current_user(credentials)
    except HTTPException:
        return None


def assert_session_owner(session_id: str, user: Dict[str, Any]) -> None:
    """按 user_id 强隔离：admin / member 均只能访问自己的方案。"""
    try:
        owner_id = get_session_owner_id(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="方案不存在") from exc
    if owner_id != user["id"]:
        raise HTTPException(status_code=404, detail="方案不存在")
