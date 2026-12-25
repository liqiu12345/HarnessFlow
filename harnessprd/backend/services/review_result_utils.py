"""
文档 Review Agent 输出的 JSON 归一化工具。

各 *ReviewAgent 可能返回略有差异的字段名；统一成前端可渲染的结构：
{ passed, summary, issues: [{ severity, section, problem, suggestion }] }
"""

from __future__ import annotations

from typing import Any, Dict, List


def normalize_document_review(parsed: Dict[str, Any], default_section: str) -> Dict[str, Any]:
    """
    把模型原始 JSON 规范成统一 review 结构。

    default_section：issue 未标明章节时的默认归类（如 "PRD" / "API"）。
    """
    issues: List[Dict[str, Any]] = []
    # 逐条清洗 issues；跳过非 dict 或空内容
    for item in parsed.get("issues") or []:
        if not isinstance(item, dict):
            continue
        # 兼容 problem / title / description 多种键名
        problem = str(item.get("problem") or item.get("title") or item.get("description") or "").strip()
        suggestion = str(item.get("suggestion") or "").strip()
        if not problem and not suggestion:
            continue
        issues.append(
            {
                "severity": item.get("severity") or "medium",
                "section": item.get("section") or item.get("category") or default_section,
                "problem": problem or suggestion,  # 至少有一句可读说明
                "suggestion": suggestion,
            }
        )

    summary = str(parsed.get("summary") or "").strip()
    passed = parsed.get("passed")
    if passed is None:
        # 无显式 passed 时：用 overall_score>=70，否则看是否有 issues
        score = parsed.get("overall_score")
        if score is not None:
            try:
                passed = int(score) >= 70
            except (TypeError, ValueError):
                passed = len(issues) == 0
        else:
            passed = len(issues) == 0

    passed = bool(passed)

    # 未通过却没有任何 issue：补一条，避免 UI 空白
    if not passed and not issues:
        if not summary:
            summary = "审查未通过，但未返回具体问题。"
        issues.append(
            {
                "severity": "medium",
                "section": default_section,
                "problem": summary,
                "suggestion": "请通读文档与质量报告，或使用「优化文档」补充修订。",
            }
        )

    return {
        "passed": passed,
        "summary": summary,
        "issues": issues,
    }


def build_parse_failed_review(default_section: str) -> Dict[str, Any]:
    """JSON 解析失败时的兜底 review，保证流水线仍能结束并提示用户重试。"""
    summary = "Review 结果解析失败"
    return {
        "passed": False,
        "summary": summary,
        "issues": [
            {
                "severity": "medium",
                "section": default_section,
                "problem": summary,
                "suggestion": "请重新生成，或使用「优化文档」手动修订。",
            }
        ],
    }
