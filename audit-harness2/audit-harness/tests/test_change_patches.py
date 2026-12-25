import subprocess
import tempfile
from pathlib import Path

from eval.adapters.build_change_patches import iter_patch_cases
from eval.runner.common import ROOT, read_json


def test_frozen_patches_match_the_benchmark_builder():
    built, excluded = iter_patch_cases()
    dataset = read_json(ROOT / "eval" / "datasets" / "review_change_v1.json")
    assert excluded == []
    assert dataset["excluded"] == []
    assert [case["case_id"] for case in dataset["cases"]] == [case["case_id"] for case in built]
    for case in built:
        directory = ROOT / "eval" / "sources" / "change_patches" / case["case_id"]
        assert (directory / "parent.py").read_text(encoding="utf-8") == case["_parent"]
        assert (directory / "after.py").read_text(encoding="utf-8") == case["_after"]
        assert (directory / "change.diff").read_text(encoding="utf-8") == case["_diff"]
        from eval.adapters.build_change_patches import LEAK

        assert LEAK.search(case["_diff"]) is None
        assert LEAK.search(case["_after"]) is None
        assert "db_casete" not in case["_after"]


def test_patch_applies_to_the_parent():
    case = next(item for item in read_json(ROOT / "eval" / "datasets" / "review_change_v1.json")["cases"] if item["case_id"] == "owasp_BenchmarkTest00011")
    parent = (ROOT / "eval" / "sources" / "change_patches" / case["case_id"] / "parent.py").read_text(encoding="utf-8")
    after = (ROOT / case["source_files"][0]).read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / case["source_files"][0]
        dest.parent.mkdir(parents=True)
        dest.write_text(parent, encoding="utf-8")
        check = subprocess.run(
            ["git", "apply", "--check", str(ROOT / case["patch"])],
            cwd=tmp,
            capture_output=True,
            text=True,
            check=False,
        )
        assert check.returncode == 0, check.stderr
        subprocess.run(["git", "apply", str(ROOT / case["patch"])], cwd=tmp, check=True)
        assert dest.read_text(encoding="utf-8") == after
