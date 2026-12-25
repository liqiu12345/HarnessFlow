"""
MCP Client HTTP API：列出 / 调用外部 Utility MCP 工具（stdio）。

与 mcp_server.py（本系统作为 Server 对外暴露）相对：这里是 Client 消费方。
前端或联调脚本可走 REST，不必直接跑 CLI。

鉴权：全部接口依赖 JWT（get_current_user）。
开关：settings.mcp_client_enabled=false 时返回 503，不挡主业务。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.deps import get_current_user
from core.config import settings
from services.mcp_client import call_mcp_tool, describe_mcp_client, list_mcp_tools

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


class CallMcpRequest(BaseModel):
    """POST /call 请求体。"""

    tool: str = Field(description="远端 MCP 工具名，如 get_utc_time / slugify_text")
    arguments: Optional[Dict[str, Any]] = Field(
        default=None, description="工具参数（与远端 inputSchema 对齐）"
    )


@router.get("/status")
async def mcp_client_status(user=Depends(get_current_user)):
    """配置摘要：是否启用、默认 Server、是否自定义 stdio。不拉起子进程。"""
    return describe_mcp_client()


@router.get("/tools")
async def mcp_list_tools(user=Depends(get_current_user)):
    """stdio 拉起外部 MCP，执行 list_tools 后返回工具清单。"""
    if not settings.mcp_client_enabled:
        raise HTTPException(
            status_code=503, detail="MCP Client 已关闭（mcp_client_enabled=false）"
        )
    try:
        tools = await list_mcp_tools()
    except Exception as exc:
        # 子进程起不来 / 握手失败 → 502，便于前端展示降级
        raise HTTPException(status_code=502, detail=f"连接 MCP Server 失败: {exc}") from exc
    return {"via": "mcp_client", "tools": tools}


@router.post("/call")
async def mcp_call_tool(body: CallMcpRequest, user=Depends(get_current_user)):
    """经 MCP Client 调用外部工具；成功返回 {tool, ok, text, via}。"""
    if not settings.mcp_client_enabled:
        raise HTTPException(
            status_code=503, detail="MCP Client 已关闭（mcp_client_enabled=false）"
        )
    name = (body.tool or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="tool 不能为空")
    try:
        result = await call_mcp_tool(name, body.arguments or {})
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"调用 MCP 工具失败: {exc}") from exc
    return result
