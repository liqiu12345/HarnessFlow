"""Stable finding identity that does not depend on a line number."""

from __future__ import annotations

import hashlib
import re


def finding_id(*, source: str, rule_id: str, file: str, evidence: str | None) -> str:
    """Build an id from tool, rule, path, and the evidence snippet."""
    snippet = re.sub(r"\s+", " ", (evidence or "").strip())
    payload = "\n".join([source, rule_id, file.replace("\\", "/"), snippet])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
