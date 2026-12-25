"""Adapter behavior uses canned Semgrep output and does not need the engine."""

import json
import subprocess
from pathlib import Path

from app.code_review.semgrep_adapter import scan_files


def test_empty_scope_is_not_a_clean_scan(tmp_path: Path):
    result = scan_files(tmp_path, [])
    assert result["status"] == "partial"
    assert result["zero_findings_means_clean"] is False
    assert result["findings"] == []


def test_missing_engine_is_not_executed(tmp_path: Path, monkeypatch):
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr("app.code_review.semgrep_adapter._binary", lambda: None)
    result = scan_files(tmp_path, [target])
    assert result["status"] == "not_executed"
    assert result["zero_findings_means_clean"] is False


def test_broken_output_is_a_failed_scan(tmp_path: Path, monkeypatch):
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr("app.code_review.semgrep_adapter._binary", lambda: "semgrep")
    monkeypatch.setattr("app.code_review.semgrep_adapter.pinned_engine", lambda: "1.2.3")
    monkeypatch.setattr("app.code_review.semgrep_adapter._engine_version", lambda binary: "1.2.3")

    class Completed:
        stdout = "not-json"
        returncode = 1

    monkeypatch.setattr(
        "app.code_review.semgrep_adapter.subprocess.run",
        lambda *args, **kwargs: Completed(),
    )
    result = scan_files(tmp_path, [target])
    assert result["status"] == "failed"
    assert result["zero_findings_means_clean"] is False


def test_timeout_is_a_failed_scan(tmp_path: Path, monkeypatch):
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr("app.code_review.semgrep_adapter._binary", lambda: "semgrep")
    monkeypatch.setattr("app.code_review.semgrep_adapter.pinned_engine", lambda: "1.2.3")
    monkeypatch.setattr("app.code_review.semgrep_adapter._engine_version", lambda binary: "1.2.3")

    def explode(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="semgrep", timeout=180)

    monkeypatch.setattr("app.code_review.semgrep_adapter.subprocess.run", explode)
    result = scan_files(tmp_path, [target])
    assert result["status"] == "failed"
    assert result["zero_findings_means_clean"] is False


def test_canned_result_becomes_one_finding(tmp_path: Path, monkeypatch):
    target = tmp_path / "sample.py"
    target.write_text("eval(request.args.get('q'))\n", encoding="utf-8")
    monkeypatch.setattr("app.code_review.semgrep_adapter._binary", lambda: "semgrep")
    monkeypatch.setattr("app.code_review.semgrep_adapter.pinned_engine", lambda: "1.2.3")
    monkeypatch.setattr("app.code_review.semgrep_adapter._engine_version", lambda binary: "1.2.3")
    payload = {
        "results": [
            {
                "check_id": "rules.semgrep.audit.python.code-injection",
                "path": str(target),
                "start": {"line": 1},
                "extra": {
                    "message": "不受信任的数据进入了 eval 或 exec。",
                    "severity": "ERROR",
                    "lines": "eval(request.args.get('q'))",
                    "metadata": {"category": "codeinj", "corresponds_to": "PY-SEC-002"},
                },
            }
        ],
        "errors": [],
    }

    class Completed:
        stdout = json.dumps(payload)
        returncode = 0

    monkeypatch.setattr(
        "app.code_review.semgrep_adapter.subprocess.run",
        lambda *args, **kwargs: Completed(),
    )
    result = scan_files(tmp_path, [target])
    assert result["status"] == "success"
    assert result["zero_findings_means_clean"] is True
    finding = result["findings"][0]
    assert finding.source == "semgrep"
    assert finding.rule_id == "audit.python.code-injection"
    assert finding.corresponds_to == "PY-SEC-002"
    assert finding.finding_id
    assert finding.line == 1


def test_version_and_scan_use_companion_from_engine_directory(tmp_path, monkeypatch):
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()
    binary = engine_dir / "semgrep"
    binary.write_text('#!/bin/sh\nexec pysemgrep "$@"\n')
    binary.chmod(0o755)
    companion = engine_dir / "pysemgrep"
    companion.write_text(
        '#!/bin/sh\nif [ "$1" = "--version" ]; then echo 1.2.3; '
        'else echo \'{"results":[],"errors":[]}\'; fi\n'
    )
    companion.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr("app.code_review.semgrep_adapter._binary", lambda: str(binary))
    monkeypatch.setattr("app.code_review.semgrep_adapter.pinned_engine", lambda: "1.2.3")
    target = tmp_path / "sample.py"
    target.write_text("x = 1\n")

    assert scan_files(tmp_path, [target])["status"] == "success"
