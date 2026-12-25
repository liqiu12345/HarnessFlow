"""
MCP Client：以 stdio 连接外部 MCP Server 并调用工具。

本系统有两种 MCP 角色：
- Server（mcp_server.py）：把检索/记忆/门禁暴露给 Cursor 等外部客户端
- Client（本文件）：本系统主动拉起/连接「别人的」MCP，list → call

默认对接 mcp_ext/utility_server.py（模拟第三方 Utility）。
换任意 Server：.env 设 MCP_STDIO_COMMAND / MCP_STDIO_ARGS。
"""

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from mcp import ClientSession, StdioServerParameters  # 官方 MCP Python SDK
from mcp.client.stdio import stdio_client  # 用子进程 stdin/stdout 当传输

BACKEND_ROOT = Path(__file__).resolve().parents[1]  # …/backend
DEFAULT_UTILITY = BACKEND_ROOT / "mcp_ext" / "utility_server.py"


def _default_server_params() -> StdioServerParameters:
    """解析要拉起的 MCP Server 进程参数。"""
    from core.config import settings

    cmd = (settings.mcp_stdio_command or "").strip()
    if cmd:
        # 自定义：例如 MCP_STDIO_COMMAND=npx  MCP_STDIO_ARGS=-y some-mcp-pkg
        args = [a for a in (settings.mcp_stdio_args or "").split(" ") if a]
        return StdioServerParameters(command=cmd, args=args)
    # 默认：当前解释器拉起仓库自带 Utility MCP
    return StdioServerParameters(
        command=sys.executable,
        args=[str(DEFAULT_UTILITY)],
        cwd=str(BACKEND_ROOT),
    )


def _content_to_text(result: Any) -> str:
    """把 CallToolResult 的 content 块压成可读字符串，方便 Agent / API 统一消费。"""
    parts: List[str] = []
    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(str(text))
        else:
            parts.append(str(block))
    if parts:
        return "\n".join(parts)
    # 部分 SDK 版本提供 structuredContent
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False)
    return json.dumps({"raw": str(result)}, ensure_ascii=False)


@asynccontextmanager
async def open_mcp_session(
    params: Optional[StdioServerParameters] = None,
) -> AsyncIterator[ClientSession]:
    """
    打开一次 MCP 会话（initialize 已完成）。
    用法：async with open_mcp_session() as session: ...
    退出 with 时子进程与管道会清理。
    """
    server = params or _default_server_params()
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()  # MCP 握手：协商能力与协议版本
            yield session


async def list_mcp_tools(
    params: Optional[StdioServerParameters] = None,
) -> List[Dict[str, Any]]:
    """list_tools：发现远端暴露了哪些工具（名、描述、入参 schema）。"""
    async with open_mcp_session(params) as session:
        listed = await session.list_tools()
        out: List[Dict[str, Any]] = []
        for t in listed.tools or []:
            out.append(
                {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": getattr(t, "inputSchema", None),
                }
            )
        return out


async def call_mcp_tool(
    name: str,
    arguments: Optional[Dict[str, Any]] = None,
    *,
    params: Optional[StdioServerParameters] = None,
) -> Dict[str, Any]:
    """call_tool：调用远端工具，归一成 {tool, ok, text, via}。"""
    async with open_mcp_session(params) as session:
        result = await session.call_tool(name, arguments or {})
        is_error = bool(getattr(result, "isError", False))
        text = _content_to_text(result)
        return {
            "tool": name,
            "ok": not is_error,
            "text": text,
            "via": "mcp_client",  # 标记来源，便于与进程内直调区分
        }


async def mcp_get_utc_time() -> Dict[str, Any]:
    """便捷封装：Utility Server 的 get_utc_time。"""
    return await call_mcp_tool("get_utc_time", {})


async def mcp_slugify(text: str, max_len: int = 48) -> Dict[str, Any]:
    """便捷封装：Utility Server 的 slugify_text。"""
    return await call_mcp_tool("slugify_text", {"text": text, "max_len": max_len})


def call_mcp_tool_sync(
    name: str,
    arguments: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    同步封装，供 LangChain StructuredTool（同步 func）使用。

    坑：若当前线程已有 running asyncio loop（FastAPI/LangGraph），
    不能再 asyncio.run，否则嵌套报错 → 开独立线程跑新 loop。
    """
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(lambda: asyncio.run(call_mcp_tool(name, arguments)))
            return fut.result(timeout=60)

    return asyncio.run(call_mcp_tool(name, arguments))


def describe_mcp_client() -> Dict[str, Any]:
    """配置树 / GET /api/mcp/status 用的摘要（不真正拉起子进程）。"""
    from core.config import settings

    custom = bool((settings.mcp_stdio_command or "").strip())
    return {
        "role": "client",
        "enabled": bool(settings.mcp_client_enabled),
        "default_server": "mcp_ext/utility_server.py",
        "custom_stdio": custom,
        "tools_exposed_to_agent": ["mcp_get_utc_time", "mcp_slugify_text"],
    }


def main(argv: Optional[List[str]] = None) -> int:
    """
    CLI 演示（面试现场常用）：

        cd backend
        python -m services.mcp_client list
        python -m services.mcp_client call get_utc_time
        python -m services.mcp_client call slugify_text --arg text=Hello世界
    """
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="HarnessPRD MCP Client")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出远端 MCP tools")
    sub.add_parser("status", help="打印 Client 配置摘要")

    call_p = sub.add_parser("call", help="调用远端工具")
    call_p.add_argument("tool", help="工具名，如 get_utc_time")
    call_p.add_argument(
        "--arg",
        action="append",
        default=[],
        help="参数 key=value，可重复",
    )

    args = parser.parse_args(argv)

    if args.cmd == "status":
        print(json.dumps(describe_mcp_client(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "list":
        tools = asyncio.run(list_mcp_tools())
        print(json.dumps({"via": "mcp_client", "tools": tools}, ensure_ascii=False, indent=2))
        return 0

    # call：把 --arg key=value 收成 dict
    arguments: Dict[str, Any] = {}
    for item in args.arg or []:
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        if v.isdigit():
            arguments[k] = int(v)
        else:
            arguments[k] = v
    result = asyncio.run(call_mcp_tool(args.tool, arguments))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
