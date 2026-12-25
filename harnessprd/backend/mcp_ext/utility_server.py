"""
外部风格的 Utility MCP Server（模拟「别人的 MCP」）。

与主站 mcp_server.py 的分工：
- mcp_server.py：本系统业务工具（检索 / 记忆 / 门禁）→ 给 Cursor 等当 Server
- 本文件：通用小工具（UTC 时间、slugify）→ 给本系统当 Client 去调的「外部 Server」

传输：stdio（FastMCP 默认）。启动：
    cd backend
    python -m mcp_ext.utility_server
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP  # 官方高层封装：装饰器注册 tool

# 进程内 MCP 应用实例；name 会出现在 Client list 的元数据里
mcp = FastMCP(
    "HarnessPRD-Utility",
    instructions="通用工具 MCP：UTC 时间、文本 slugify。供 HarnessPRD 以 Client 接入。",
)


@mcp.tool()
def get_utc_time() -> str:
    """返回当前 UTC 时间（ISO8601）。无副作用，适合演示 MCP Client 调用。"""
    return datetime.now(timezone.utc).isoformat()


@mcp.tool()
def slugify_text(text: str, max_len: int = 48) -> str:
    """
    把文本压成适合文件名/ID 的短 slug（小写、连字符）。
    保留中日韩字符，去掉其它符号；空串兜底 untitled。
    """
    raw = (text or "").strip().lower()
    # 非字母数字/CJK → 连字符
    raw = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("-")
    if not raw:
        raw = "untitled"
    return raw[: max(1, int(max_len))]


if __name__ == "__main__":
    # stdio：父进程（MCP Client）通过管道读写本进程
    mcp.run(transport="stdio")
