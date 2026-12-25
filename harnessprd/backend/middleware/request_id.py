"""
Request ID 中间件。

为每个 HTTP 请求保证有一个 X-Request-ID：
- 客户端已带则沿用（便于前后端串联日志）
- 否则服务端生成 req_xxxxxxxxxxxx
并写回响应头；若带 X-Session-ID 则一并放入上下文。
"""

import uuid  # 生成短随机 request_id

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from core.request_context import set_request_id, set_session_id


class RequestIdMiddleware(BaseHTTPMiddleware):
    """在 dispatch 中注入上下文，并在响应上回传 X-Request-ID。"""

    async def dispatch(self, request: Request, call_next) -> Response:
        # 优先复用客户端传入的追踪号，否则生成 12 位 hex
        request_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
        set_request_id(request_id)

        # 方案 ID 可选：用于日志关联，不强制每个请求都有
        session_id = request.headers.get("X-Session-ID")
        if session_id:
            set_session_id(session_id)

        # 继续后续中间件与路由处理
        response = await call_next(request)
        # 无论成功失败都回传，方便前端在错误页展示
        response.headers["X-Request-ID"] = request_id
        return response
