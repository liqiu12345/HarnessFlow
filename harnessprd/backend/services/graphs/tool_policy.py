"""
Worker 工具白名单（按角色最小权限）。

安全模型：
1. bind_tools 前：filter_tools_for_role —— 模型根本看不到越权工具
2. 执行前：filter_tool_calls —— 即使模型仍发出越权 tool_calls 也拦下
3. 记账：record_violations → degradation.policy_violations → Harness 断言可读

Supervisor / human_gate：无工具（只调度 / 等人审）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Set

# 角色 → 允许的工具名集合（与 lc_tools.build_agent_tools 中的 name 对齐）
ROLE_TOOL_WHITELIST: Dict[str, Set[str]] = {
    "supervisor": set(),  # 主管只路由，不调工具
    "human_gate": set(),  # 人审节点无工具
    "researcher": {
        "search_knowledge",  # 业务知识库检索
        "search_agent_memory",  # 协作记忆检索
        "save_agent_memory",  # 写入记忆（仅研究员可写）
        "mcp_get_utc_time",  # 经 MCP Client 调外部工具
        "mcp_slugify_text",
    },
    "writer": {
        "search_knowledge",  # 写稿时可补检索，但不能 save_memory / 跑门禁
        "search_agent_memory",
        "mcp_slugify_text",  # 有限 MCP：做 slug 无副作用
    },
    "critic": {
        "run_structure_gate",  # 结构门禁只给批评者
        "search_knowledge",  # 核对引用是否站得住
    },
}


def allowed_tools_for(role: str) -> Set[str]:
    """查表白名单；未知角色返回空集（最安全默认：什么都不能调）。"""
    return set(ROLE_TOOL_WHITELIST.get((role or "").strip(), set()))


def filter_tools_for_role(tools: Sequence[Any], role: str) -> List[Any]:
    """
    按角色裁剪 StructuredTool 列表，再交给 llm.bind_tools。
    白名单为空 → 返回 []，模型无法发起任何 tool_call。
    """
    allowed = allowed_tools_for(role)
    if not allowed:
        return []
    out: List[Any] = []
    for t in tools:
        # LangChain 工具对象通常有 .name；兜底看 __name__
        name = getattr(t, "name", None) or getattr(t, "__name__", None)
        if name and str(name) in allowed:
            out.append(t)
    return out


def filter_tool_calls(
    tool_calls: Optional[Sequence[Any]],
    role: str,
) -> tuple[List[Any], List[Dict[str, Any]]]:
    """
    第二道闸：过滤模型已经发出的 tool_calls。
    返回 (保留列表, 违规明细)；违规不静默吞掉，要进 policy_violations。
    """
    allowed = allowed_tools_for(role)
    kept: List[Any] = []
    violations: List[Dict[str, Any]] = []
    for tc in tool_calls or []:
        # tool_call 可能是 dict 或带 .name 的对象
        if isinstance(tc, dict):
            name = tc.get("name")
        else:
            name = getattr(tc, "name", None)
        name_s = str(name or "")
        if name_s in allowed:
            kept.append(tc)
        else:
            violations.append(
                {"role": role, "tool": name_s, "reason": "not_in_whitelist"}
            )
    return kept, violations


def record_violations(
    degradation: Optional[Dict[str, Any]],
    violations: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """把本轮违规追加进 degradation，供 Job 收尾 Harness 断言读取。"""
    deg = dict(degradation or {})
    prev = list(deg.get("policy_violations") or [])
    prev.extend(violations)
    deg["policy_violations"] = prev
    return deg
