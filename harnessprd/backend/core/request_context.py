"""
HTTP 请求上下文。

用 contextvars 在异步任务之间传递 request_id / session_id，
避免把这些标识层层当函数参数传递；中间件写入，日志与 SSE 错误事件读取。
"""

from contextvars import ContextVar  # 协程安全的「线程局部」变量
from typing import Optional

# 当前请求的追踪 ID（响应头 X-Request-ID 同源）
request_id_var: ContextVar[Optional[str]] = ContextVar("request_id", default=None)
# 可选：前端通过 X-Session-ID 传入的方案 ID
session_id_var: ContextVar[Optional[str]] = ContextVar("session_id", default=None)


def get_request_id() -> Optional[str]:
    """读取当前协程上下文中的 request_id；无则 None。"""
    return request_id_var.get()


def get_session_id() -> Optional[str]:
    """读取当前协程上下文中的 session_id；无则 None。"""
    return session_id_var.get()


def set_request_id(request_id: str) -> None:
    """由 RequestIdMiddleware 在请求入口设置。"""
    request_id_var.set(request_id)


def set_session_id(session_id: str) -> None:
    """由 RequestIdMiddleware 在请求头存在时设置。"""
    session_id_var.set(session_id)
