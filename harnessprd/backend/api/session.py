"""
方案持久化 API：/api/session 列表、详情、保存、删除、export-delivery。
按 JWT user_id 强隔离（admin 可看全部列表，但删除他人方案仍需归属或 admin）。
"""


from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from typing import Any, Dict, List, Optional

from api.deps import assert_session_owner, get_current_user
from services.delivery_export_service import build_delivery_zip
from services.http_headers import build_attachment_content_disposition
from services.session_service import (
    delete_session,
    get_session,
    list_sessions,
    save_session,
)

router = APIRouter(prefix="/api/session", tags=["session"])


class SessionSummary(BaseModel):
    id: str
    user_id: Optional[str] = None
    title: str
    entry_mode: Optional[str] = None
    current_stage: Optional[str] = None
    status: Optional[str] = None
    created_at: str
    updated_at: str


class SessionListResponse(BaseModel):
    items: List[SessionSummary]


class SaveSessionRequest(BaseModel):
    id: Optional[str] = None
    session_data: Dict[str, Any]


class SaveSessionResponse(BaseModel):
    id: str
    title: str


class SessionDetailResponse(BaseModel):
    id: str
    user_id: Optional[str] = None
    title: str
    entry_mode: Optional[str] = None
    current_stage: Optional[str] = None
    status: Optional[str] = None
    created_at: str
    updated_at: str
    session_data: Dict[str, Any]


class OkResponse(BaseModel):
    ok: bool = True


@router.get("/list", response_model=SessionListResponse)
async def api_list_sessions(user=Depends(get_current_user)):
    # 方案按 user_id 强隔离；admin 与 member 均只看自己的方案。
    # admin 额外能力见 /api/auth/users。
    items = list_sessions(user["id"], include_all=False)
    return SessionListResponse(items=items)


@router.get("/{session_id}/export-delivery")
async def api_export_delivery(session_id: str, user=Depends(get_current_user)):
    assert_session_owner(session_id, user)
    try:
        data, filename = build_delivery_zip(session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="方案不存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": build_attachment_content_disposition(filename)},
    )


@router.get("/{session_id}", response_model=SessionDetailResponse)
async def api_get_session(session_id: str, user=Depends(get_current_user)):
    assert_session_owner(session_id, user)
    try:
        return get_session(session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="方案不存在")


@router.post("/save", response_model=SaveSessionResponse)
async def api_save_session(request: SaveSessionRequest, user=Depends(get_current_user)):
    if request.id:
        assert_session_owner(request.id, user)
    try:
        return save_session(request.session_data, request.id, user_id=user["id"])
    except KeyError:
        raise HTTPException(status_code=404, detail="方案不存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{session_id}", response_model=OkResponse)
async def api_delete_session(session_id: str, user=Depends(get_current_user)):
    assert_session_owner(session_id, user)
    try:
        delete_session(session_id)
        return OkResponse()
    except KeyError:
        raise HTTPException(status_code=404, detail="方案不存在")
