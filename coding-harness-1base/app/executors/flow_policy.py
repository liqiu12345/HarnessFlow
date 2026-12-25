"""Enforce flow-exported tool policy inside the coding executor subprocess."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any


def load_policy(workspace: Path) -> dict[str, Any]:
    explicit = (os.environ.get("FLOW_TOOL_POLICY_PATH") or "").strip()
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path(workspace) / ".flow" / "tool_policy.json")
    # Legacy path from pre-rename workspaces.
    candidates.append(Path(workspace) / ".hub" / "tool_policy.json")
    for path in candidates:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
    # Env-only fallback
    allowed = os.environ.get("FLOW_ALLOWED_TOOLS", "").strip()
    denied = os.environ.get("FLOW_DENIED_TOOLS", "").strip()
    if allowed or denied:
        return {
            "allowed_tools": [x.strip() for x in allowed.split(",") if x.strip()]
            or ["list_dir", "read_file", "write_file", "finish"],
            "denied_tools": [x.strip() for x in denied.split(",") if x.strip()],
            "path_deny_patterns": [],
            "workspace_jail": True,
            "max_tool_rounds": int(os.environ.get("EXECUTOR_MAX_TOOL_ROUNDS") or 80),
        }
    return {}


def filter_tools(tools: list[dict], policy: dict[str, Any]) -> list[dict]:
    if not policy:
        return tools
    allowed = {str(x) for x in (policy.get("allowed_tools") or [])}
    denied = {str(x).lower() for x in (policy.get("denied_tools") or [])}
    out: list[dict] = []
    for tool in tools:
        name = ((tool.get("function") or {}).get("name") or "").strip()
        if name.lower() in denied:
            continue
        if allowed and name not in allowed:
            continue
        out.append(tool)
    return out or tools


def check_tool_call(
    *,
    name: str,
    args: dict[str, Any],
    workspace: Path,
    policy: dict[str, Any],
) -> dict[str, Any] | None:
    """Return an error result dict if denied; None if allowed."""
    if not policy:
        return None
    denied = {str(x).lower() for x in (policy.get("denied_tools") or [])}
    allowed = {str(x) for x in (policy.get("allowed_tools") or [])}
    if name.lower() in denied:
        return {"ok": False, "error": f"flow policy denied tool: {name}"}
    if allowed and name not in allowed:
        return {"ok": False, "error": f"flow policy tool not allowed: {name}"}

    path_val = str(args.get("path") or "")
    if path_val:
        for pat in policy.get("path_deny_patterns") or []:
            if re.search(pat, path_val, flags=re.IGNORECASE):
                return {
                    "ok": False,
                    "error": f"flow policy denied path `{path_val}` by /{pat}/",
                }
        if policy.get("workspace_jail", True):
            try:
                root = Path(workspace).resolve()
                target = (root / path_val).resolve()
                if root != target and root not in target.parents:
                    return {
                        "ok": False,
                        "error": f"flow policy path jail escape: {path_val}",
                    }
            except OSError:
                return {"ok": False, "error": f"flow policy invalid path: {path_val}"}
    return None
