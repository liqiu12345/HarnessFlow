"""Merge findings only when the rule meaning and the evidence both match."""

from __future__ import annotations

import re

from app.code_review.models import ReviewFinding


def _snippet(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def merge_findings(
    ast_findings: list[ReviewFinding],
    semgrep_findings: list[ReviewFinding],
    semgrep_to_ast: dict[str, str],
) -> list[ReviewFinding]:
    """Keep both records unless a Semgrep rule corresponds to an AST rule and the snippet matches."""
    used: set[int] = set()
    merged: list[ReviewFinding] = []
    for item in semgrep_findings:
        ast_rule = item.corresponds_to or semgrep_to_ast.get(item.rule_id)
        partner = None
        for index, other in enumerate(ast_findings):
            if index in used or other.rule_id != ast_rule or other.file != item.file:
                continue
            left = _snippet(item.evidence)
            right = _snippet(other.evidence)
            if left and right and (left == right or left in right or right in left):
                partner = index
                break
        if partner is None:
            merged.append(item)
            continue
        used.add(partner)
        other = ast_findings[partner]
        merged.append(
            item.model_copy(
                update={
                    "also_detected_by": sorted(set([*item.also_detected_by, other.source])),
                }
            )
        )
    for index, other in enumerate(ast_findings):
        if index not in used:
            merged.append(other)
    return merged
