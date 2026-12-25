"""Build change-mode patches from the locked BenchmarkPython cases.

The after file keeps the benchmark behavior. Names that reveal the labeled
category are removed. The parent differs only at the sink, and the patch is
the unified diff from parent to after. Labels stay in the review label file.
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any

from eval.runner.common import ROOT, read_json, sha256_text, write_json

SOURCE_ROOT = ROOT / "eval" / "sources" / "owasp_python" / "testcode"
OUTPUT_ROOT = ROOT / "eval" / "sources" / "change_patches"
DATASET_PATH = ROOT / "eval" / "datasets" / "review_change_v1.json"
BENCHMARK_COMMIT = "f1291485808b66e20ddb6b01b10dc71b3df8c8ba"
LEAK = re.compile(r"(?<![A-Za-z])(?:codeinj|cmdi|sqli)(?![A-Za-z])", re.IGNORECASE)
_CATEGORY_PATTERNS = (
    r"(?<![A-Za-z])codeinj-00(?![A-Za-z])",
    r"(?<![A-Za-z])cmdi-00(?![A-Za-z])",
    r"(?<![A-Za-z])sqli-00(?![A-Za-z])",
    r"(?<![A-Za-z])codeinj(?![A-Za-z])",
    r"(?<![A-Za-z])cmdi(?![A-Za-z])",
    r"(?<![A-Za-z])sqli(?![A-Za-z])",
)


def neutralize(text: str) -> str:
    """Remove category names from benchmark source before it enters a patch."""
    neutralized = text
    for pattern in _CATEGORY_PATTERNS:
        neutralized = re.sub(pattern, "case", neutralized, flags=re.IGNORECASE)
    return neutralized


def build_parent(after: str, category: str, expected_safe: bool) -> str | None:
    """Return the pre-change file, or None when the sink pattern is not recognized."""
    if category == "codeinj":
        return _parent_codeinj(after, expected_safe)
    if category == "cmdi":
        return _parent_cmdi(after, expected_safe)
    if category == "sqli":
        return _parent_sqli(after, expected_safe)
    return None


def make_diff(relative: str, parent: str, after: str) -> str:
    """Build a git unified diff that updates one repository path."""
    body = "".join(
        difflib.unified_diff(
            parent.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        )
    )
    if not body:
        return ""
    return f"diff --git a/{relative} b/{relative}\n{body}"


def iter_patch_cases() -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Construct patch cases from review_v1 without writing them."""
    dataset = read_json(ROOT / "eval" / "datasets" / "review_v1.json")
    labels = {
        item["case_id"]: item
        for item in read_json(ROOT / "eval" / "labels" / "review_v1.json")["labels"]
    }
    built: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    for case in dataset["cases"]:
        if case["source"] != "owasp_python" or case["split"] != "test":
            continue
        category = labels[case["case_id"]]["category"]
        source_name = case["case_id"].removeprefix("owasp_")
        original = (SOURCE_ROOT / f"{source_name}.py").read_text(encoding="utf-8")
        after = neutralize(original)
        if LEAK.search(after):
            excluded.append({"case_id": case["case_id"], "reason": "中性化后仍含类别词"})
            continue
        parent = build_parent(after, category, case["expected_safe"])
        relative = f"eval/sources/change_patches/{case['case_id']}/after.py"
        diff = make_diff(relative, parent, after) if parent is not None else ""
        if parent is None or not diff or LEAK.search(diff):
            excluded.append({"case_id": case["case_id"], "reason": "无法形成不含类别词的合法差异"})
            continue
        built.append(
            {
                "case_id": case["case_id"],
                "family_id": case["family_id"],
                "split": "test",
                "source": "owasp_python",
                "source_ref": f"{BENCHMARK_COMMIT}:{source_name}",
                "language": "python",
                "source_files": [relative],
                "patch": f"eval/sources/change_patches/{case['case_id']}/change.diff",
                "label_scope": case["label_scope"],
                "measurement_group": "in_scope",
                "expected_safe": case["expected_safe"],
                "sha256": sha256_text(after),
                "_parent": parent,
                "_after": after,
                "_diff": diff,
            }
        )
    return built, excluded


def write_patch_dataset() -> None:
    """Write the frozen patch files and review_change_v1 dataset."""
    built, excluded = iter_patch_cases()
    for case in built:
        directory = OUTPUT_ROOT / case["case_id"]
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "parent.py").write_text(case["_parent"], encoding="utf-8")
        (directory / "after.py").write_text(case["_after"], encoding="utf-8")
        (directory / "change.diff").write_text(case["_diff"], encoding="utf-8")
    public = []
    for case in built:
        public.append({key: value for key, value in case.items() if not key.startswith("_")})
    write_json(
        DATASET_PATH,
        {
            "schema_version": "1.0",
            "dataset_version": "review_change_v1",
            "suite": "review",
            "rule_map": "eval/labels/rule_map.json",
            "source_dataset": "eval/datasets/review_v1.json",
            "benchmark_commit": BENCHMARK_COMMIT,
            "construction": (
                "每题保留锁定 Benchmark 的行为，并去掉路径和注释中的类别词。"
                "缺陷题的父版本把汇点改成字面量或参数化写法，patch 再恢复原汇点。"
                "安全对照题的父版本把汇点改成直接使用 param，patch 恢复原安全写法。"
                "标签仍在 eval/labels/review_v1.json，不进入 patch。"
            ),
            "cases": public,
            "excluded": excluded,
        },
    )


def _parent_codeinj(after: str, expected_safe: bool) -> str | None:
    def replace(line: str) -> str:
        if expected_safe:
            return re.sub(r"\b(eval|exec)\s*\([^)\n]*\)", r"\1(param)", line, count=1)
        if re.search(r"\beval\s*\(", line):
            return re.sub(r"\beval\s*\([^)\n]*\)", 'eval("1")', line, count=1)
        return re.sub(r"\bexec\s*\([^)\n]*\)", 'exec("x = 1")', line, count=1)

    return _replace_first(after, lambda line: bool(re.search(r"\b(eval|exec)\s*\(", line)), replace)


def _parent_cmdi(after: str, expected_safe: bool) -> str | None:
    if expected_safe:
        if "echo {bar}" not in after:
            return None
        return after.replace("echo {bar}", "echo {param}", 1)
    updated = re.sub(r"echo \{(?:bar|param)\}", "echo ok", after, count=1)
    return updated if updated != after else None


def _parent_sqli(after: str, expected_safe: bool) -> str | None:
    if expected_safe:
        if "password = ?" not in after:
            return None
        updated = after.replace("password = ?", r"password = \'{param}\'", 1)
        updated = re.sub(r"execute\(\s*sql\s*,\s*\([^)\n]*\)\s*\)", "execute(sql)", updated, count=1)
        return updated if updated != after else None
    updated = re.sub(r"password = \\'\{(?:bar|param)\}\\'", "password = ?", after, count=1)
    if updated == after:
        return None
    return re.sub(r"execute\(\s*sql\s*\)", 'execute(sql, ("ok",))', updated, count=1)


def _replace_first(text: str, predicate, replacer) -> str | None:
    lines = text.splitlines(keepends=True)
    changed = False
    output: list[str] = []
    for line in lines:
        ending = "\n" if line.endswith("\n") else ""
        body = line[:-1] if ending else line
        if not changed and predicate(body):
            replacement = replacer(body)
            if replacement != body:
                output.append(replacement + ending)
                changed = True
                continue
        output.append(line)
    if not changed:
        return None
    return "".join(output)


def main() -> None:
    write_patch_dataset()
    payload = read_json(DATASET_PATH)
    print(f"patches {len(payload['cases'])} excluded {len(payload['excluded'])}")


if __name__ == "__main__":
    main()
