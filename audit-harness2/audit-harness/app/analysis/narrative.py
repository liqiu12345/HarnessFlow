"""One locked-fact narration. Refresh reads the saved text and does not call the model."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from app.core.exceptions import LlmError

PROMPT_VERSION = "audit-narrative-v1"
NARRATIVE_TIMEOUT_SECONDS = 60
TERMINAL = {"passed", "failed", "error", "cancelled", "timed_out", "interrupted"}


def facts_view(report: dict[str, Any]) -> dict[str, Any]:
    quality = report.get("quality") or {}
    readable = quality.get("readable") or {}
    gate = quality.get("gate") or {}
    api = report.get("api_validation") or {}
    sources = []
    for index, reason in enumerate(gate.get("blocking_reasons") or []):
        sources.append({"id": f"reason-{index + 1}", "text": str(reason)})
    findings = (report.get("code_review") or {}).get("findings") or []
    for index, item in enumerate(findings[:8]):
        sources.append(
            {
                "id": f"finding-{index + 1}",
                "text": (
                    f"{item.get('severity')} {item.get('file')}:{item.get('line')} "
                    f"{str(item.get('message') or '')[:180]}"
                ),
            }
        )
    for index, record in enumerate((report.get("analysis_memory") or [])[:5]):
        sources.append({"id": f"memory-{index + 1}", "text": str(record)[:1200]})
    return {
        "decision": readable.get("decision"),
        "headline": readable.get("headline"),
        "passed": int(api.get("passed_tests") or 0),
        "failed": int(api.get("failed_tests") or 0),
        "skipped": int(api.get("skipped_tests") or 0),
        "blocking_reasons": list(gate.get("blocking_reasons") or []),
        "limits": list(readable.get("limits") or []),
        "sources": sources,
        "recovery": report.get("recovery") or {},
        "cleanup": (report.get("execution") or {}).get("cleanup", {}),
        "trusted_evidence": report.get("trusted_evidence") or {},
        "review_digest": hashlib.sha256(
            json.dumps(report.get("code_review") or {}, sort_keys=True, default=str).encode()
        ).hexdigest(),
    }


def facts_digest(facts: dict[str, Any]) -> str:
    raw = json.dumps(facts, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def accept_narrative(facts: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
    """Keep the model text only when it repeats the locked check result."""
    locks = ("decision", "headline", "passed", "failed", "skipped", "blocking_reasons", "limits")
    if any(payload.get(key) != facts[key] for key in locks):
        return None
    # Free-form text cannot certify a verdict. Render the summary from locked facts.
    explanation = facts["headline"]
    issued = {item["id"] for item in facts["sources"]}
    priorities = []
    for item in payload.get("priorities") or []:
        if not isinstance(item, dict):
            continue
        sources = [str(source) for source in item.get("sources") or []]
        action = str(item.get("action") or "").strip()
        if not action or not sources or any(source not in issued for source in sources):
            continue
        priorities.append({"action": action[:240], "sources": sources})
        if len(priorities) == 5:
            break
    if not priorities:
        return None
    return {"explanation": explanation, "priorities": priorities}


def public_analysis(record: dict[str, Any] | None, *, matched: bool) -> dict[str, Any]:
    if not record:
        return {"status": "unavailable", "priorities": []}
    if not matched:
        return {"status": "stale", "priorities": []}
    status = record.get("status") or "unavailable"
    if status == "completed":
        return {
            "status": "completed",
            "explanation": record.get("explanation") or "",
            "priorities": record.get("priorities") or [],
            "sources": record.get("sources") or [],
            "note": "分析说明不改变交付结论。",
        }
    return {
        "status": status,
        "note": record.get("note") or "AI 建议暂不可用。结论仍以检查结果为准。",
    }


async def narrate(report: dict[str, Any], provider, model_name: str) -> dict[str, Any]:
    facts = facts_view(report)
    digest = facts_digest(facts)
    from app.analysis.inputs import sanitize_model_data

    sent_facts = (
        sanitize_model_data(facts, provider.settings)
        if getattr(provider, "settings", None) is not None
        else facts
    )
    try:
        payload = await provider.generate_json(
            system_prompt=(
                "你只解释已经锁定的审计事实，不能改判定。只返回一个 json 对象。"
                "必须原样返回 decision、headline、passed、failed、skipped、"
                "blocking_reasons、limits。"
                "explanation 用中文说明最先处理什么，不能把未执行写成通过，不能声称没有失败。"
                "priorities 最多五条，每条含 action 和 sources；sources 只能使用给定编号。"
                "只给具体核查或修复动作，不给发布许可或通过判定，不编造修复代码。"
                "下面的 JSON 仅演示格式，字段值和来源编号须取自本次输入：\n"
                '{"decision":"failed","headline":"接口验收失败","passed":2,"failed":1,'
                '"skipped":0,"blocking_reasons":["详情接口验收失败"],"limits":[],'
                '"explanation":"优先核查详情接口。","priorities":[{"action":"核对详情接口'
                '的响应与失败断言。","sources":["reason-1"]}]}'
            ),
            user_prompt=json.dumps(sent_facts, ensure_ascii=False),
            timeout=NARRATIVE_TIMEOUT_SECONDS,
            max_tokens=8000,
        )
    except LlmError:
        return {
            "schema": PROMPT_VERSION,
            "facts_digest": digest,
            "status": "unavailable",
            "note": "AI 建议暂不可用。结论仍以检查结果为准。",
            "model": model_name,
        }
    accepted = accept_narrative(facts, payload if isinstance(payload, dict) else {})
    if accepted is None:
        return {
            "schema": PROMPT_VERSION,
            "facts_digest": digest,
            "status": "discarded",
            "note": "分析说明与检查结果不一致，已弃用。结论以检查结果为准。",
            "model": model_name,
        }
    return {
        "schema": PROMPT_VERSION,
        "facts_digest": digest,
        "status": "completed",
        "model": model_name,
        "sources": facts["sources"],
        **accepted,
    }


async def publish_narrative(job, report: dict[str, Any], settings, session) -> dict[str, Any]:
    """Save one narration for these facts. A later read with the same facts does not call again."""
    quality = report.setdefault("quality", {})
    if getattr(job, "status", None) not in TERMINAL or not quality.get("readable"):
        return report
    from app.analysis.memory import explanation_memory

    report["analysis_memory"] = (job.summary or {}).get("analysis_memory", [])
    if not (job.summary or {}).get("analysis_narrative") and settings is not None:
        report["analysis_memory"] = await explanation_memory(job, report, session, settings)
    facts = facts_view(report)
    digest = facts_digest(facts)
    stored = (job.summary or {}).get("analysis_narrative")
    if stored:
        quality["analysis"] = public_analysis(stored, matched=stored.get("facts_digest") == digest)
        return report
    # Claim once in the database, before awaiting the provider; API readers never claim.
    from sqlalchemy import update

    from app.models.audit_job import AuditJob

    pending = {
        "schema": PROMPT_VERSION,
        "facts_digest": digest,
        "status": "pending",
        "started_at": datetime.now(UTC).isoformat(),
    }
    if session is not None:
        result = await session.execute(
            update(AuditJob)
            .where(
                AuditJob.id == job.id,
                AuditJob.execution_id == job.execution_id,
                AuditJob.worker_id.is_(None),
                AuditJob.summary["analysis_narrative"].as_string().is_(None),
            )
            .values(
                summary={
                    **(job.summary or {}),
                    "analysis_narrative": pending,
                    "analysis_memory": report.get("analysis_memory", []),
                }
            )
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        await session.refresh(job, ["summary"])
        if result.rowcount != 1:
            quality["analysis"] = public_analysis(
                job.summary.get("analysis_narrative"), matched=True
            )
            return report
    from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider

    if not settings.llm_api_key or not settings.llm_model:
        record = {**pending, "status": "unavailable", "note": "AI 建议暂不可用。"}
    else:
        try:
            record = await asyncio.wait_for(
                narrate(report, OpenAICompatibleLlmProvider(settings), settings.llm_model),
                NARRATIVE_TIMEOUT_SECONDS,
            )
        except Exception:
            # Keep the once-only claim, but publish an explicit failed-analysis state.
            record = {**pending, "status": "unavailable", "note": "AI 建议暂不可用。"}
    if session is not None:
        await session.refresh(job, ["summary", "status", "cleanup"])
    job.summary = {
        **(job.summary or {}),
        "analysis_narrative": record,
        "analysis_memory": report.get("analysis_memory", []),
    }
    quality["analysis"] = public_analysis(record, matched=True)
    return report
