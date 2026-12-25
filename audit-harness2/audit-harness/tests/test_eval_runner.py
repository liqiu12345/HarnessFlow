import json
from pathlib import Path

from eval.runner.common import validate_experiment
from eval.runner.review_exec import run_review


def test_validate_rejects_a_split_family(tmp_path: Path):
    dataset = tmp_path / "dataset.json"
    dataset.write_text(
        json.dumps(
            {
                "suite": "review",
                "dataset_version": "bad",
                "cases": [
                    {
                        "case_id": "a",
                        "family_id": "same",
                        "split": "dev",
                        "source_files": ["eval/sources/custom/d01.py"],
                        "measurement_group": "in_scope",
                    },
                    {
                        "case_id": "b",
                        "family_id": "same",
                        "split": "test",
                        "source_files": ["eval/sources/custom/d02.py"],
                        "measurement_group": "in_scope",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    experiment = tmp_path / "experiment.json"
    experiment.write_text(
        json.dumps(
            {
                "experiment_id": "bad",
                "suite": "review",
                "dataset": str(dataset),
                "split": "test",
                "groups": [{"name": "baseline", "mode": "ast_current"}],
                "repeats": 1,
                "concurrency": 1,
            }
        ),
        encoding="utf-8",
    )
    problems = validate_experiment(experiment)
    assert any("crosses splits" in problem for problem in problems)


def test_runner_scans_the_real_file(tmp_path: Path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run_review(
        run_dir,
        {"groups": [{"name": "baseline", "mode": "ast_current"}]},
        [
            {
                "case_id": "dev_exec",
                "source": "custom",
                "label_scope": ["codeinj"],
                "expected_safe": False,
                "source_files": ["eval/sources/custom/d01.py"],
            }
        ],
    )
    row = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert row["status"] == "completed"
    assert row["files_scanned"] == ["eval/sources/custom/d01.py"]
    assert any(item["rule_id"] == "PY-SEC-002" for item in row["findings"])


def test_missing_model_is_not_a_fake_review(tmp_path: Path, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "")
    get_settings.cache_clear()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    try:
        run_review(
            run_dir,
            {"requires_model": True, "groups": [{"name": "llm", "mode": "change_llm"}]},
            [{"case_id": "dev_exec"}],
        )
    finally:
        get_settings.cache_clear()
    row = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert row["status"] == "not_executed"
    assert row["findings"] == []
    assert "假模型" in row["reason"]


def test_change_llm_records_real_call_without_auto_score(tmp_path: Path, monkeypatch):
    from app.providers.llm.openai_compatible import OpenAICompatibleLlmProvider
    from eval.runner.scoring import score_review

    async def fake_generate(self, *, system_prompt, user_prompt):
        assert "codeinj" not in user_prompt.lower()
        assert "cmdi" not in user_prompt.lower()
        assert "sqli" not in user_prompt.lower()
        source = "eval/sources/change_patches/owasp_BenchmarkTest00074/after.py"
        assert "def BenchmarkTest00074_post" in user_prompt
        rows = (ROOT / source).read_text(encoding="utf-8").splitlines()
        line = next(index for index, row in enumerate(rows, start=1) if "exec(bar)" in row)
        return {
            "findings": [
                {
                    "severity": "high",
                    "category": "patch_review",
                    "file": source,
                    "line": line,
                    "message": "check the sink",
                    "suggestion": "review the change",
                    "evidence": "exec(bar)",
                    "auto_verifiable": False,
                }
            ],
            "test_suggestions": [],
        }

    monkeypatch.setattr(OpenAICompatibleLlmProvider, "generate_json", fake_generate)
    from eval.runner.common import ROOT, read_json

    dataset = read_json(ROOT / "eval" / "datasets" / "review_change_v1.json")
    case = next(item for item in dataset["cases"] if item["case_id"] == "owasp_BenchmarkTest00074")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run_review(run_dir, {"groups": [{"name": "llm", "mode": "change_llm"}]}, [case])
    row = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert row["status"] == "needs_review"
    assert row["llm"]["called"] is True
    assert any(item["rule_id"] == "LLM-REVIEW-001" for item in row["findings"])
    labels = {
        case["case_id"]: {
            "category": "codeinj",
            "expected_safe": False,
            "expected_rules": ["PY-SEC-002"],
        }
    }
    metrics = score_review([row], labels)
    assert metrics["groups"] == {}
    assert metrics["incomplete"][0]["status"] == "needs_review"
