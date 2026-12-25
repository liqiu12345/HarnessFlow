"""
结束态评估报告：供 UI 与 ZIP 内 quality-report.md。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def build_quality_report(
    *,
    session_data: Dict[str, Any],
    snapshots: Dict[str, Dict[str, Any]],
    stale_warnings: Optional[List[str]] = None,
    citations: Optional[List[Dict[str, Any]]] = None,
    unsupported_claims: Optional[List[str]] = None,
    degradation: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    docs: Dict[str, Any] = {}
    overall_passed = True
    for doc_type, snap in snapshots.items():
        content = (snap.get("content") or "").strip()
        if not content:
            continue
        gate = snap.get("quality_gate") or {}
        review = snap.get("review") or {}
        passed = bool(gate.get("passed", True))
        if gate and not passed:
            overall_passed = False
        docs[doc_type] = {
            "version_no": snap.get("version_no"),
            "quality_gate": gate,
            "review_summary": review.get("summary"),
            "review_passed": review.get("passed"),
            "char_count": len(content),
        }

    report = {
        "title": "HarnessPRD Quality Report",
        "overall_passed": overall_passed,
        "baseline_confirmed": bool(session_data.get("prdBaselineConfirmed")),
        "documents": docs,
        "stale_warnings": list(stale_warnings or []),
        "citations": list(citations or []),
        "unsupported_claims": list(unsupported_claims or []),
        "degradation": dict(degradation or {}),
    }
    return report


def render_quality_report_md(report: Dict[str, Any]) -> str:
    lines = [
        f"# {report.get('title') or 'Quality Report'}",
        "",
        f"- 总体门禁：{'通过' if report.get('overall_passed') else '未通过'}",
        f"- PRD 基线已确认：{'是' if report.get('baseline_confirmed') else '否'}",
        "",
        "## 文档",
        "",
    ]
    docs = report.get("documents") or {}
    labels = {"prd": "PRD", "api-docs": "接口文档", "prompts": "提示词"}
    if not docs:
        lines.append("（无文档）")
    for key, label in labels.items():
        doc = docs.get(key)
        if not doc:
            continue
        gate = doc.get("quality_gate") or {}
        gate_text = "通过" if gate.get("passed") else ("未通过" if gate else "未跑门禁")
        score = gate.get("score")
        score_text = f"，{score} 分" if score is not None else ""
        lines.append(f"### {label}")
        lines.append(f"- 版本：v{doc.get('version_no')}" if doc.get("version_no") else "- 版本：无")
        lines.append(f"- quality_gate：{gate_text}{score_text}")
        if doc.get("review_summary"):
            lines.append(f"- Review：{doc['review_summary']}")
        lines.append(f"- 正文长度：{doc.get('char_count', 0)} 字符")
        lines.append("")

    stale = report.get("stale_warnings") or []
    if stale:
        lines.extend(["## 过期/派生警告", ""])
        for w in stale:
            lines.append(f"- {w}")
        lines.append("")

    claims = report.get("unsupported_claims") or []
    if claims:
        lines.extend(["## 可能无依据断言", ""])
        for c in claims:
            lines.append(f"- {c}")
        lines.append("")

    cites = report.get("citations") or []
    if cites:
        lines.extend(["## 检索引用", ""])
        for c in cites[:30]:
            src = c.get("source") or c.get("collection") or "unknown"
            title = c.get("title") or c.get("chunk_id") or ""
            lines.append(f"- [{src}] {title}")
        lines.append("")

    deg = report.get("degradation") or {}
    if deg:
        lines.extend(["## 降级策略", ""])
        for k, v in deg.items():
            lines.append(f"- {k}: {v}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
