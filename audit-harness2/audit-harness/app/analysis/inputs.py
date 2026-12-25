"""Frozen analysis inputs and read-only views of existing project memory."""

import difflib
import re

from app.analysis.controller import readable_path
from app.projects.onboarding import digest, git
from app.projects.snapshot import plan
from app.services.project_analysis_service import sanitized_materials


def capture(
    repo,
    settings,
    *,
    config_path,
    scope="full",
    branch=None,
    commit=None,
    include_untracked=False,
    allow_dirty=False,
):
    manifest, raw = plan(
        repo,
        scope=scope,
        branch=branch,
        commit=commit,
        include_untracked=include_untracked,
        allow_dirty=allow_dirty,
        config_path=config_path,
    )
    texts = {}
    for name, data in raw.items():
        if readable_path(name) and len(data) <= 200000 and b"\0" not in data:
            try:
                texts[name] = data.decode("utf-8")
            except UnicodeError:
                continue
    files = sanitized_materials({"files": texts}, settings)["files"]
    records = []
    for name in (".audit-harness/PROJECT.md", ".audit-harness/KNOWN_ISSUES.md"):
        if name in files:
            records.append(
                dict(
                    id=digest([name, files[name]]),
                    source=name,
                    kind="project_declaration",
                    version=manifest["head"],
                    applicability="reference_only",
                    text=files[name][:4000],
                )
            )
    changes, remaining = [], 8000
    for name in manifest["changed_paths"][:100]:
        if not readable_path(name) or remaining <= 0:
            continue
        try:
            old = git(repo, "show", f"{manifest['base_commit']}:{name}", binary=True).decode()
        except (ValueError, UnicodeError):
            old = ""
        # Sanitize both sides before sharing a diff; removed secrets are secrets too.
        old = sanitized_materials({"files": {name: old}}, settings)["files"][name]
        diff = "\n".join(
            difflib.unified_diff(
                old.splitlines(),
                files.get(name, "").splitlines(),
                fromfile="a/" + name,
                tofile="b/" + name,
            )
        )
        changes.append(diff[:remaining])
        remaining -= len(changes[-1])
    context = dict(
        kind="coverage" if scope == "full" else "impact",
        scope=scope,
        head=manifest["head"],
        base=manifest["base_commit"],
        changed_paths=manifest["changed_paths"][:100],
        diff="\n".join(changes),
        instruction="基于明确材料和实际断言，指出覆盖缺口及相关变更影响；记忆仅作参考。",
    )
    from app.schemas.acceptance_test import AcceptanceTest

    context["test_schema"] = AcceptanceTest.model_json_schema()
    context["materials"] = list(files)[:100]
    memory = {"records": records}
    metadata = dict(
        protocol="analysis-tools-v2",
        source_digest=manifest["digest"],
        material_digest=digest(files),
        memory_digest=digest(memory),
        context_digest=digest(context),
        scope=scope,
    )
    return files, memory, context, metadata


def sanitize_model_data(value, settings):
    from app.environments.security import Redactor
    from app.security.artifacts import redactor_for

    cleaned = Redactor([settings.llm_api_key]).clean(redactor_for(settings).clean(value))

    def visit(item):
        if isinstance(item, dict):
            return {
                key: "[REDACTED]"
                if re.search(
                    r"(?i)(authorization|cookie|password|secret|api[_-]?key|access[_-]?token)", key
                )
                else visit(val)
                for key, val in item.items()
            }
        if isinstance(item, list):
            return [visit(v) for v in item]
        if isinstance(item, str):
            return re.sub(
                r"(?im)(\b[\w-]*(?:api[_-]?key|token|password|secret)[\w-]*[\"']?\s*[:=]\s*)[^\n]+",
                r"\1[REDACTED]",
                item,
            )
        return item

    return visit(cleaned)
