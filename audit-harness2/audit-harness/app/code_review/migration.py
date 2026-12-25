"""Correspondence between AST rules and the local Semgrep pack."""

from __future__ import annotations

import json
from pathlib import Path


MIGRATION_PATH = Path(__file__).resolve().parents[2] / "rules" / "semgrep" / "migration.json"


def load_migration(path: Path | None = None) -> dict:
    """Load the versioned correspondence table."""
    target = path or MIGRATION_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def disabled_ast_rules(table: dict | None = None) -> set[str]:
    """Return AST rules the formal audit should stop calling."""
    payload = table if table is not None else load_migration()
    return {
        item["ast_rule"]
        for item in payload["rules"]
        if item.get("decision") == "migrated" and item.get("ast_rule")
    }


def semgrep_to_ast(table: dict | None = None) -> dict[str, str]:
    """Map a Semgrep rule id to the AST rule it is compared against."""
    payload = table if table is not None else load_migration()
    mapped = {}
    for item in payload["rules"]:
        if item.get("semgrep_rule") and item.get("ast_rule"):
            mapped[item["semgrep_rule"]] = item["ast_rule"]
    return mapped
