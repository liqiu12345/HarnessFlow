"""
认证 API：注册 / 登录 / 当前用户 / admin 列用户。
"""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.deps import get_current_user
from services.auth_service import (
    AuthError,
    authenticate_user,
    create_access_token,
    list_users,
    register_user,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    id: str
    username: str
    role: str
    created_at: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class UserListResponse(BaseModel):
    items: List[UserOut]


@router.post("/register", response_model=TokenResponse)
async def api_register(request: RegisterRequest):
    try:
        user = register_user(request.username, request.password, role="member")
    except AuthError as exc:
        status = 409 if exc.code == "username_taken" else 400
        raise HTTPException(status_code=status, detail=exc.message) from exc
    token = create_access_token(user)
    return TokenResponse(access_token=token, user=UserOut(**user))


@router.post("/login", response_model=TokenResponse)
async def api_login(request: LoginRequest):
    try:
        user = authenticate_user(request.username, request.password)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc
    token = create_access_token(user)
    return TokenResponse(access_token=token, user=UserOut(**user))


@router.get("/me", response_model=UserOut)
async def api_me(user=Depends(get_current_user)):
    return UserOut(**user)


@router.get("/users", response_model=UserListResponse)
async def api_list_users(user=Depends(get_current_user)):
    """admin 可列全部用户；member 仅看到自己（最小角色差异）。"""
    if user["role"] == "admin":
        items = list_users()
    else:
        items = [user]
    return UserListResponse(items=[UserOut(**u) for u in items])
