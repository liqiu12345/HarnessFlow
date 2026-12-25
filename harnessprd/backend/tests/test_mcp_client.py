"""MCP Client 对接 Utility Server（不依赖外网 / 第三方服务）。"""

from __future__ import annotations

import asyncio

from services.mcp_client import call_mcp_tool, list_mcp_tools, mcp_get_utc_time, mcp_slugify


def test_list_utility_mcp_tools():
    tools = asyncio.run(list_mcp_tools())
    names = {t["name"] for t in tools}
    assert "get_utc_time" in names
    assert "slugify_text" in names


def test_call_get_utc_time_via_mcp():
    pack = asyncio.run(mcp_get_utc_time())
    assert pack.get("ok") is True
    assert pack.get("via") == "mcp_client"
    assert "T" in (pack.get("text") or "")  # ISO8601 粗检


def test_call_slugify_via_mcp():
    pack = asyncio.run(mcp_slugify("Hello 世界 Demo!", max_len=32))
    assert pack.get("ok") is True
    text = pack.get("text") or ""
    assert "hello" in text.lower() or "世界" in text or "-" in text


def test_call_mcp_tool_unknown():
    pack = asyncio.run(call_mcp_tool("not_a_real_tool_xyz", {}))
    assert pack.get("via") == "mcp_client"
    # 未知工具：ok=False，或 text 里带 error/未知 提示
    text = (pack.get("text") or "").lower()
    assert pack.get("ok") is False or "error" in text or "unknown" in text or "not" in text
