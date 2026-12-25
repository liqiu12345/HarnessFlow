"""外部风格 MCP 扩展（Utility Server），供本仓库以 Client 调用。"""

from __future__ import annotations

from pathlib import Path

UTILITY_SERVER_PATH = Path(__file__).resolve().parent / "utility_server.py"
