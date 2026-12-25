"""引用落地与无依据断言粗检；stale 降权。"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


def downweight_stale(results: List[Dict[str, Any]], *, stale_ids: Optional[set] = None) -> List[Dict[str, Any]]:
    stale_ids = stale_ids or set()
    out = []
    for item in results:
        row = dict(item)
        score = float(row.get("rrf_score") or row.get("score") or 0)
        if row.get("id") in stale_ids or (row.get("metadata") or {}).get("stale"):
            score *= 0.3
            row["stale_downweighted"] = True
        row["rrf_score"] = score
        out.append(row)
    out.sort(key=lambda x: x.get("rrf_score") or 0, reverse=True)
    return out


_ASSERT_PATTERNS = [
    re.compile(r"(必须|一定|永远|绝对|全部用户).{0,20}(支持|实现|完成)"),
    re.compile(r"(保证|确保).{0,30}(99\.9%|零故障|永不)"),
]


def detect_unsupported_claims(text: str, citations: List[Dict[str, Any]]) -> List[str]:
    """若正文出现强断言但引用为空或片段无关，标出可疑句。"""
    if not (text or "").strip():
        return []
    claims: List[str] = []
    cite_blob = " ".join(
        (c.get("snippet") or c.get("title") or "") for c in (citations or [])
    ).lower()
    for line in text.splitlines():
        line = line.strip()
        if len(line) < 8:
            continue
        if any(p.search(line) for p in _ASSERT_PATTERNS):
            # 引用为空，或关键名词未出现在引用里
            tokens = re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z]{3,}", line)
            if not citations:
                claims.append(line)
                continue
            if tokens and not any(tok.lower() in cite_blob for tok in tokens[:4]):
                claims.append(line)
    return claims[:20]


def format_citation_footnotes(citations: List[Dict[str, Any]]) -> str:
    if not citations:
        return ""
    lines = ["", "---", "### 引用", ""]
    for i, c in enumerate(citations, 1):
        lines.append(
            f"[{i}] {c.get('source') or c.get('collection')} · {c.get('title')} — {c.get('snippet')}"
        )
    return "\n".join(lines)
