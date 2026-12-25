"""Report publication and isolation, including Git-tracked outputs."""

import json
import subprocess
from pathlib import Path

import pytest

from app.code_review.patch_scope import extract_python_files_from_patch
from app.code_review.scanner import CodeReviewScanner
from app.core.config import DATA_ROOT, PROJECT_ROOT, Settings
from app.projects.input_policy import filter_patch
from app.projects.onboarding import atomic_json, read_text
from app.projects.snapshot import SnapshotStore, plan
from app.schemas.audit import AuditCreateRequest
from app.services.project_analysis_service import project_materials
from app.services.project_report_export import export_project_report


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True, text=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    (root / "app.py").write_text("value = 1\n")
    (root / ".audit-harness/reports/old").mkdir(parents=True)
    (root / ".audit-harness/reports/old/report.py").write_text("OLD_REPORT_CONTEXT\n")
    (root / ".audit-harness/run_app.py").write_text("print('server')\n")
    (root / ".audit-harness/unselected.py").write_text("UNSELECTED_CONTEXT\n")
    (root / ".audit-harness/seed.sql").write_text("select 1;\n")
    atomic_json(
        root,
        ".audit-harness/project.json",
        {
            "startup": {"command": "python .audit-harness/run_app.py", "port": 8000},
            "input_files": [".audit-harness/seed.sql"],
        },
    )
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "base")
    return root


@pytest.mark.parametrize("scope", ["full", "branch", "worktree", "commit"])
def test_tracked_and_untracked_reports_do_not_enter_inputs(repo, tmp_path, scope):
    if scope in {"branch", "commit"}:
        git(repo, "checkout", "-b", "feature")
    (repo / "app.py").write_text("value = 2\n")
    (repo / ".audit-harness/reports/old/report.py").write_text("CHANGED_REPORT_CONTEXT\n")
    if scope in {"branch", "commit"}:
        git(repo, "add", ".")
        git(repo, "-c", "user.name=Test", "-c", "user.email=test@local", "commit", "-m", "change")
    (repo / ".audit-harness/reports/new.json").write_text('{"context":"UNTRACKED_REPORT"}')
    manifest, files = plan(
        repo,
        scope=scope,
        branch="main" if scope == "branch" else None,
        commit="HEAD" if scope == "commit" else None,
        include_untracked=True,
    )
    assert not any("reports/" in name or "unselected.py" in name for name in files)
    assert ".audit-harness/run_app.py" in files and ".audit-harness/seed.sql" in files
    assert not any("reports/" in name for name in manifest["comparison_paths"])
    before = manifest["digest"]
    (repo / ".audit-harness/reports/new.json").write_text("new report contents")
    assert (
        plan(
            repo,
            scope=scope,
            branch="main" if scope == "branch" else None,
            commit="HEAD" if scope == "commit" else None,
            include_untracked=True,
        )[0]["digest"]
        == before
    )
    request = AuditCreateRequest(
        repo=str(repo),
        requester_id="test",
        llm_policy="disabled",
        audit_mode="full" if scope == "full" else "change",
        source_scope=scope,
        comparison_branch="main" if scope == "branch" else None,
        comparison_commit="HEAD" if scope == "commit" else None,
        include_untracked=True,
    )
    store = SnapshotStore(Settings(_env_file=None, workspace_root=tmp_path / "data/jobs"))
    store.freeze(request)
    assert not (store.source(request.input_snapshot) / ".audit-harness/reports").exists()
    assert "REPORT_CONTEXT" not in (request.patch or "")


def test_explicit_report_reference_and_scan_or_model_routes_are_blocked(repo):
    with pytest.raises(ValueError, match="运行产物"):
        read_text(repo, ".audit-harness/reports/old/report.py")
    material = project_materials(repo, purpose="acceptance")
    assert "REPORT_CONTEXT" not in json.dumps(material)
    files = CodeReviewScanner().collect_files(
        repo, scoped_files=["app.py", ".audit-harness/reports/old/report.py"]
    )
    assert files == [repo / "app.py"]
    patch = (
        "diff --git a/.audit-harness/reports/old/report.py "
        "b/.audit-harness/reports/old/report.py\n+OLD_REPORT_CONTEXT\n"
    )
    patch += "diff --git a/app.py b/app.py\n+value = 2\n"
    assert "REPORT_CONTEXT" not in filter_patch(patch)
    unified = (
        "--- a/.audit-harness/reports/report.md\n"
        "+++ b/.audit-harness/reports/report.md\n+OLD_REPORT_CONTEXT\n"
    )
    assert filter_patch(unified) == ""
    assert extract_python_files_from_patch(patch) == [Path("app.py")]
    cfg = json.loads((repo / ".audit-harness/project.json").read_text())
    cfg["acceptance"] = {"document": ".audit-harness/reports/old/report.py"}
    atomic_json(repo, ".audit-harness/project.json", cfg)
    with pytest.raises(ValueError, match="运行产物"):
        plan(repo)


def test_report_bundle_is_saved_and_does_not_change_next_input(repo):
    before = plan(repo)[0]["digest"]
    report = {
        "audit_id": "task",
        "status": "passed",
        "quality": {"gate": {"status": "inconclusive"}},
    }
    result = export_project_report(report, repo, lambda r: "# 审计报告\n")
    assert result["status"] == "passed"
    assert json.loads(Path(result["json"]).read_text())["status"] == "passed"
    assert plan(repo)[0]["digest"] == before
    assert "report_export" not in report


@pytest.mark.parametrize("problem", ["symlink", "render"])
def test_export_failure_does_not_mutate_audit_or_overwrite_other_paths(repo, tmp_path, problem):
    if problem == "symlink":
        outside = tmp_path / "outside"
        outside.mkdir()
        (repo / ".audit-harness/reports/task").symlink_to(outside, target_is_directory=True)

    def render(report):
        if problem == "render":
            raise RuntimeError("render failure")
        return "report"

    report = {"audit_id": "task", "status": "passed"}
    result = export_project_report(report, repo, render)
    assert result["status"] == "failed" and report["status"] == "passed"
    assert not list((repo / ".audit-harness/reports").glob(".candidate-report-*"))
    if problem == "symlink":
        assert not list(outside.iterdir())


def test_default_runtime_data_is_outside_tool_checkout():
    assert not DATA_ROOT.is_relative_to(PROJECT_ROOT)
    assert Settings(_env_file=None).workspace_root == DATA_ROOT / "audits"


def test_storage_move_preserves_history_and_relocates_only_path_references(tmp_path):
    import sqlite3

    from app.services.storage_migration import relocate_database

    old, new = tmp_path / "old.db", tmp_path / "data/new.db"
    with sqlite3.connect(old) as db:
        db.execute(
            "CREATE TABLE audit_jobs(id TEXT PRIMARY KEY, workspace_path TEXT, "
            "summary JSON, command TEXT)"
        )
        db.execute(
            "INSERT INTO audit_jobs VALUES(?,?,?,?)",
            (
                "task",
                "tmp/audits/task/workspace",
                json.dumps({"report": "tmp/audits/task/report.md"}),
                "cd tmp/audits/task",
            ),
        )
    info = relocate_database(old, new, [("tmp/audits", "/user-data/audits")])
    assert info["integrity"] == "ok"
    with sqlite3.connect(new) as db:
        row = db.execute("SELECT * FROM audit_jobs").fetchone()
        assert row[1] == "/user-data/audits/task/workspace"
        assert json.loads(row[2])["report"] == "/user-data/audits/task/report.md"
        assert row[3] == "cd tmp/audits/task"
    with sqlite3.connect(old) as db:
        assert db.execute("SELECT workspace_path FROM audit_jobs").fetchone()[0].startswith("tmp/")
    with pytest.raises(ValueError, match="已存在"):
        relocate_database(old, new, [])
