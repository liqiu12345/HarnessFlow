"""Review and compile additive test proposals; applying them requires explicit confirmation."""

from copy import deepcopy

from app.analysis.controller import AnalysisWorkspace, run_analysis
from app.api_testing.suite_validator import validate_suite
from app.core.exceptions import LlmError
from app.projects.onboarding import digest
from app.schemas.acceptance_test import AcceptanceTest, AcceptanceTestSuite, JsonAssertion


def compile_proposal(suite, result, *, read_only=False):
    proposed = deepcopy(suite)
    applied = []
    for index, suggestion in enumerate(result.get("suggestions") or []):
        candidate = deepcopy(proposed)
        try:
            if suggestion.get("extend_test"):
                target = next(t for t in candidate["tests"] if t["id"] == suggestion["extend_test"])
                additions = [
                    JsonAssertion.model_validate(a).model_dump()
                    for a in suggestion.get("assertions") or []
                ]
                if not additions:
                    continue
                target.setdefault("assertions", []).extend(
                    a for a in additions if a not in target.get("assertions", [])
                )
            elif suggestion.get("test"):
                test = AcceptanceTest.model_validate(suggestion["test"])
                if read_only and test.method != "GET":
                    continue
                if any(t["id"] == test.id for t in candidate["tests"]):
                    continue
                candidate["tests"].append(test.model_dump(mode="json"))
            else:
                continue
            validate_suite(AcceptanceTestSuite.model_validate(candidate))
        except (ValueError, KeyError, StopIteration):
            continue
        suggestion["executable"] = True
        applied.append(index + 1)
        proposed = candidate
    if applied:
        result.update(
            proposed_suite=proposed,
            applied_suggestions=applied,
            before_digest=digest(suite),
            after_digest=digest(proposed),
        )
    return result


async def review_suite(
    repo, suite, model, *, files=None, memory=None, context=None, read_only=False, model_suite=None
):
    if not callable(getattr(model, "complete", None)):
        return {
            "status": "unavailable",
            "suggestions": [],
            "requires_confirmation": True,
            "gate_effect": "none",
            "note": "模型提供器不支持工具分析，沿用现有套件。",
        }
    workspace = AnalysisWorkspace(
        repo,
        suite=model_suite if model_suite is not None else suite,
        files=files,
        memory=memory,
        task=context,
    )
    try:
        result = await run_analysis(workspace, model)
    except (LlmError, ValueError):
        result = dict(status="unavailable", suggestions=[])
    result.update(requires_confirmation=True, gate_effect="none")
    compile_proposal(suite, result, read_only=read_only)
    result["note"] = (
        "本次没有 AI 充分性分析，沿用现有套件。"
        if result.get("status") != "completed"
        else "补测提案可在确认后应用，保留原有断言。"
        if result.get("proposed_suite")
        else "本次仅发现覆盖缺口，没有可应用的补测提案，沿用现有套件。"
        if result.get("suggestions")
        else "没有形成可引用的补充建议，沿用现有套件。"
    )
    return result
