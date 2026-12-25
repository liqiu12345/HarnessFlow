"""Fingerprint used to align the same issue across audits."""

from __future__ import annotations

import hashlib
import re

from app.code_review.models import ReviewFinding


def fingerprint(
    *,
    rule_id: str,
    file: str,
    evidence: str | None,
    corresponds_to: str | None = None,
) -> str:
    """Hash the canonical rule, path, and evidence. Line and tool stay out."""
    rule = (corresponds_to or rule_id).strip()
    path = file.replace("\\", "/").strip()
    snippet = re.sub(r"\s+", " ", (evidence or "").strip())
    payload = "\n".join([rule, path, snippet])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def stamp(finding: ReviewFinding) -> None:
    """Fill the comparison fingerprint from the finding's own fields."""
    finding.fingerprint = fingerprint(
        rule_id=finding.rule_id,
        file=finding.file,
        evidence=finding.evidence,
        corresponds_to=finding.corresponds_to,
    )
