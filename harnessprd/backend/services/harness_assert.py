"""
Harness 断言套件：Job 收尾的确定性校验（不是再叫一次 LLM 主观打分）。

与 LLM Judge（evaluation/judge.py）的区别：
- 断言：规则/结构/权限/是否检索过 —— 可复现、零模型费用
- Judge：需求覆盖率语义评分 —— 贵、有抖动，走离线评测线

失败策略：
- high 失败 → force_hitl / needs_review，runner 可强制再进人审
- medium 失败 → 记入明细，不挡「passed」主结论
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from services.quality_gate import run_quality_gate  # 规则型结构门禁（不调模型）


def _check(
    check_id: str,
    label: str,
    passed: bool,
    *,
    severity: str = "high",
    detail: str = "",
) -> Dict[str, Any]:
    """单条断言结果的统一形状，方便前端 / 导出 / LangSmith 对照。"""
    return {
        "id": check_id,
        "label": label,
        "passed": passed,
        "severity": severity,  # high | medium
        "detail": detail or "",
    }


def run_harness_assertions(
    *,
    draft: str,
    tool_trace: Optional[List[Dict[str, Any]]] = None,
    degradation: Optional[Dict[str, Any]] = None,
    hitl_decision: Optional[Dict[str, Any]] = None,
    turn: int = 0,
    max_turns: int = 12,
    baseline_ok: Optional[bool] = None,
    doc_type: str = "prd",
) -> Dict[str, Any]:
    """
    在 Worker 协作收束之后、交付出门之前执行。

    返回：
      passed: 无 high 失败
      force_hitl / needs_review: 有 high 失败则 True
      checks: 逐条明细
      quality_gate: 结构门禁原始报告
    """
    tools = tool_trace or []  # 图内真实工具调用轨迹
    deg = degradation or {}  # 含 policy_violations、cot_degraded 等
    checks: List[Dict[str, Any]] = []

    # ---------- 1) 结构门禁：章节/表格等契约，语义对错另说 ----------
    gate = run_quality_gate(doc_type or "prd", draft or "", {})
    gate_ok = bool(gate.get("passed", True))
    checks.append(
        _check(
            "structure_gate",
            "PRD 结构 quality_gate",
            gate_ok,
            severity="high",
            detail=str(gate.get("summary") or gate.get("failed_count") or ""),
        )
    )

    # ---------- 2) 至少检索过一次：防「闭门造车」空引用 ----------
    searched = any(t.get("tool") == "search_knowledge" for t in tools)
    checks.append(
        _check(
            "has_retrieval",
            "至少一次 search_knowledge",
            searched,
            severity="high",
            detail=f"tool_calls={len(tools)}",
        )
    )

    # ---------- 3) 白名单越权：双层安全的最后一道记账校验 ----------
    violations = list(deg.get("policy_violations") or [])
    checks.append(
        _check(
            "no_policy_violation",
            "Worker 工具白名单无越权",
            len(violations) == 0,
            severity="high",
            detail=json_safe(violations[:5]),
        )
    )

    # ---------- 4) 轮次预算：防 Agent 互相踢皮球烧 Token ----------
    turn_ok = int(turn) <= int(max_turns)
    checks.append(
        _check(
            "turn_budget",
            "协作轮次未超限",
            turn_ok,
            severity="medium",  # 超限通常已强制 FINISH，记 medium 告警
            detail=f"turn={turn}/max={max_turns}",
        )
    )

    # ---------- 5) HITL 动作合法性（有决策时才检） ----------
    if hitl_decision:
        action = (hitl_decision.get("action") or "").strip()
        hitl_ok = action in ("approve", "revise", "cancel", "timeout") or action == ""
        checks.append(
            _check(
                "hitl_action",
                "HITL 决策动作合法",
                hitl_ok,
                severity="medium",
                detail=f"action={action}",
            )
        )

    # ---------- 6) 基线（下游派生场景可选传入） ----------
    if baseline_ok is not None:
        checks.append(
            _check(
                "baseline",
                "需求基线有效",
                bool(baseline_ok),
                severity="high",
                detail="baseline_ok=" + str(baseline_ok),
            )
        )

    # ---------- 7) 草稿非空：最底线交付物 ----------
    checks.append(
        _check(
            "draft_nonempty",
            "产出草稿非空",
            bool((draft or "").strip()),
            severity="high",
            detail=f"chars={len(draft or '')}",
        )
    )

    # 汇总：只有 high 失败才把 passed 打成 False，并建议强制人审
    high_fails = [c for c in checks if not c["passed"] and c["severity"] == "high"]
    medium_fails = [c for c in checks if not c["passed"] and c["severity"] != "high"]
    passed = len(high_fails) == 0
    force_hitl = len(high_fails) > 0

    return {
        "passed": passed,
        "force_hitl": force_hitl,
        "needs_review": force_hitl,  # 简历/前端口径别名
        "high_fail_count": len(high_fails),
        "medium_fail_count": len(medium_fails),
        "checks": checks,
        "quality_gate": gate,
        "version": "v3",
    }


def json_safe(obj: Any) -> str:
    """断言 detail 字段用：把对象压成短 JSON，失败则截断 str。"""
    import json

    try:
        return json.dumps(obj, ensure_ascii=False)[:500]
    except Exception:
        return str(obj)[:500]
