"""Identity of the rule pack used by one full scan."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from app.code_review.migration import MIGRATION_PATH, disabled_ast_rules
from app.code_review.semgrep_adapter import ENGINE_PIN, RULE_DIR


AST_RULES = (
    "PY-SEC-001",
    "PY-SEC-002",
    "PY-SEC-004",
    "PY-SEC-005",
    "PY-SEC-006",
    "PY-REL-001",
    "PY-REL-002",
    "PY-MAINT-001",
)


def ruleset_hash() -> str:
    """Hash the local rule files that decide a scan's meaning."""
    digest = hashlib.sha256()
    for path in [ENGINE_PIN, MIGRATION_PATH, *sorted(RULE_DIR.glob("*.yaml"))]:
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def enabled_rules() -> set[str]:
    """Return canonical rule ids that a formal full scan still applies."""
    enabled = {rule for rule in AST_RULES if rule not in disabled_ast_rules()}
    if not RULE_DIR.is_dir():
        return enabled
    for path in RULE_DIR.glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        for rule_id in re.findall(r"^\s*- id:\s*(\S+)", text, flags=re.MULTILINE):
            enabled.add(rule_id)
        for canonical in re.findall(r"corresponds_to:\s*(\S+)", text):
            enabled.add(canonical)
    return enabled
