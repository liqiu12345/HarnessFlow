import asyncio
from pathlib import Path

from app.analysis.controller import AnalysisWorkspace, run_analysis
from app.quality.readable import build_readable


class Scripted:
    def __init__(self, responses):
        self.responses = list(responses)

    async def complete(self, _transcript):
        return self.responses.pop(0)


def test_saved_legacy_policy_keeps_original_judgment():
    from app.services.quality_service import QualityService
    from tests.test_recovery_facts import report

    data = report(mode="existing")
    data["project_policy"] = {"policy_id": "old", "version": 1, "new_unwaived_high_max": 0}
    data["environment"]["deployment"] = {"status": "unknown"}
    data["local_checks"] = [{"name": "backend_tests", "status": "not_executed"}]
    data["code_review"]["comparison"] = {
        "baseline_audit_id": None,
        "comparable": False,
        "items": [],
    }
    quality = QualityService().build(data)
    reasons = quality["gate"]["blocking_reasons"]
    assert quality["gate"]["status"] == "inconclusive"
    assert quality["readable"]["decision"] == "supplement"
    assert "缺少可比较的审计基线" in reasons
    assert "本地检查未执行，缺少本次交付证据" in reasons
    assert "目标部署与本次代码的对应关系尚未确认" in reasons
    text = build_readable(
        {
            "api_validation": {
                "executed": True,
                "passed_tests": 0,
                "failed_tests": 1,
                "skipped_tests": 0,
            },
            "code_review": {"scan_status": "success", "counts": {"high": 0}},
        },
        {
            "status": "fail",
            "blocking_reasons": ["关键接口全部通过"],
            "history": {"status": "not_performed"},
        },
    )
    assert text["decision"] == "fail"
    assert "未通过" in text["headline"]
    assert "关键接口全部通过" not in text["overview"]
    assert "关键接口全部通过" not in text["reason"]


def test_supplement_conclusion_separates_counts_reason_and_scope():
    from app.quality.readable import build_readable

    text = build_readable(
        {
            "api_validation": {
                "executed": True,
                "passed_tests": 6,
                "failed_tests": 0,
                "skipped_tests": 4,
            },
            "code_review": {
                "scan_status": "success",
                "counts": {"high": 0, "medium": 4, "low": 11},
                "findings": [
                    {
                        "severity": "medium",
                        "file": "backend/core/config.py",
                        "line": 44,
                        "message": "疑似把密钥直接写进了源码。",
                    },
                    {
                        "severity": "medium",
                        "file": "backend/core/config.py",
                        "line": 45,
                        "message": "hardcoded secret",
                    },
                ],
            },
            "environment": {
                "mode": "temporary",
                "facts": {"service_state": "ready", "application_state": "running"},
                "cleanup": {"status": "passed"},
            },
            "dependency_image": {"image": "audit-harness/python-deps:abc"},
            "recovery": {"attempts": [], "decision": {"retry": False}},
        },
        {
            "status": "inconclusive",
            "blocking_reasons": ["部分接口因没有可用查询数据未执行", "关键接口全部通过"],
            "history": {"status": "not_performed"},
        },
    )
    assert text["verdict"] == "还不能通过"
    assert text["counts"]["passed"] == 6
    assert text["counts"]["skipped"] == 4
    assert text["counts"]["failed"] == 0
    assert "通过 6，未执行 4，失败 0" in text["overview"]
    assert "阻断级 0，中危 4，低危 11" in text["overview"]
    assert "服务已就绪，这次没有故障重试，环境已清理。" in text["overview"]
    assert text["reason"] == "有 4 个接口未执行，不能计为通过。"
    assert "关键接口全部通过" not in text["reason"]
    assert text["notices"][0].startswith("另外发现：")
    assert "config.py:44" in text["notices"][0]
    assert "config.py:45" in text["notices"][1]
    assert "第一次审计" in text["limits"][0]


def test_tools_reject_escape_unknown_names_and_bad_citations(tmp_path: Path):
    (tmp_path / "api.py").write_text("def save():\n    return 1\n", encoding="utf-8")
    outside = tmp_path.parent / "secret.txt"
    (tmp_path / "link").symlink_to(outside)
    workspace = AnalysisWorkspace(
        tmp_path, suite={"tests": [{"id": "read", "method": "GET", "path": "/item"}]}
    )
    denied = workspace.execute("read_source", {"path": "../secret.txt"})
    assert "error" in denied
    assert "error" in workspace.execute("run_shell", {"command": "ls"})
    found = workspace.execute("search_code", {"query": "def save"})
    model = Scripted(
        [
            {"tool_calls": [{"name": "get_test_cases", "arguments": {}}]},
            {
                "final": {
                    "suggestions": [
                        {"behavior": "再次读取", "gap": "缺少字段断言", "sources": ["not-issued"]},
                        {
                            "behavior": "再次读取",
                            "gap": "缺少字段断言",
                            "sources": [found["source_id"]],
                        },
                    ]
                }
            },
        ]
    )
    result = asyncio.run(run_analysis(workspace, model))
    assert result["dropped_citations"] == 2
    assert result["suggestions"] == []
    assert result["status"] == "partial"


def test_narrative_keeps_locked_facts_and_drops_a_false_pass():
    from app.analysis.narrative import accept_narrative, facts_view

    report = {
        "api_validation": {"passed_tests": 6, "failed_tests": 0, "skipped_tests": 4},
        "code_review": {
            "findings": [{"severity": "medium", "file": "a.py", "line": 4, "message": "key"}]
        },
        "quality": {
            "readable": {
                "decision": "supplement",
                "headline": "结果需要补充验证。",
                "limits": ["没有历史基线，不能比较新增或修复。"],
            },
            "gate": {"blocking_reasons": ["部分接口因没有可用查询数据未执行"]},
        },
    }
    facts = facts_view(report)
    kept = accept_narrative(
        facts,
        {
            **facts,
            "explanation": "先补齐没有查询数据而未执行的接口。",
            "priorities": [{"action": "补查询数据", "sources": ["reason-1"]}],
        },
    )
    assert kept["explanation"] == facts["headline"]
    assert (
        accept_narrative(facts, {**facts, "passed": 10, "explanation": "先补齐未执行的查询。"})
        is None
    )
    assert accept_narrative(facts, {**facts, "explanation": "接口已全部通过。"}) is None


def test_changed_facts_withdraw_saved_suggestions():
    from app.analysis.narrative import public_analysis

    shown = public_analysis(
        {
            "status": "completed",
            "facts_digest": "old",
            "priorities": [{"action": "先补查询数据"}],
            "explanation": "旧说明",
        },
        matched=False,
    )
    assert shown["priorities"] == []
    assert shown["status"] == "stale"


def test_saved_narrative_is_not_regenerated_on_refresh():
    import asyncio

    from app.analysis.narrative import facts_digest, facts_view, publish_narrative

    report = {
        "api_validation": {"passed_tests": 1, "failed_tests": 0, "skipped_tests": 0},
        "quality": {
            "readable": {"decision": "pass", "headline": "本次约定的检查已通过。", "limits": []},
            "gate": {"blocking_reasons": []},
        },
    }

    class Job:
        id = "job"
        status = "passed"
        summary = {}

    class Session:
        async def commit(self):
            return None

    facts = facts_view(report)
    job = Job()
    job.summary = {
        "analysis_narrative": {
            "facts_digest": facts_digest(facts),
            "status": "completed",
            "explanation": "检查已完成。",
            "priorities": [],
        }
    }
    asyncio.run(publish_narrative(job, report, settings=None, session=Session()))
    assert report["quality"]["analysis"]["explanation"] == "检查已完成。"


def test_existing_suite_review_returns_cited_suggestions_without_changing_the_gate(tmp_path: Path):
    from app.analysis.suite_review import review_suite

    (tmp_path / "api.py").write_text("def read():\n    return 1\n", encoding="utf-8")
    suite = {"tests": [{"id": "read", "method": "GET", "path": "/item"}]}

    class Model:
        def __init__(self):
            self.calls = 0

        async def complete(self, transcript):
            self.calls += 1
            if self.calls == 1:
                return {"tool_calls": [{"name": "get_test_cases", "arguments": {}}]}
            source = transcript[-1]["tool_results"][0]["source_id"]
            return {
                "final": {
                    "suggestions": [
                        {"behavior": "读取详情", "gap": "缺少字段断言", "sources": [source]}
                    ]
                }
            }

    result = asyncio.run(review_suite(tmp_path, suite, Model()))
    assert result["gate_effect"] == "none"
    assert result["suggestions"][0]["executable"] is False
    assert "没有可应用的补测提案" in result["note"]


def test_final_turn_cannot_request_more_tools(tmp_path: Path):
    workspace = AnalysisWorkspace(tmp_path)
    model = Scripted(
        [
            {"tool_calls": [{"name": "list_materials", "arguments": {}}]},
            {"tool_calls": [{"name": "list_materials", "arguments": {"page": 2}}]},
            {"tool_calls": [{"name": "get_project_memory", "arguments": {}}]},
        ]
    )
    result = asyncio.run(run_analysis(workspace, model))
    assert result["status"] == "partial"
    assert result["suggestions"] == []
