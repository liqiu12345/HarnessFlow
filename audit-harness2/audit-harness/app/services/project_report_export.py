"""Publish sanitized report copies; project files are never trusted evidence."""

import json
import os
import shutil
import tempfile
from pathlib import Path

from app.security.evidence import checked_id
from app.security.files import inside


def export_project_report(report, repo, renderer):
    staging = None
    try:
        repo = Path(repo).absolute()
        if repo != repo.resolve():
            raise ValueError("project path changed")
        audit_id = checked_id(report["audit_id"])
        parent = inside(repo, repo / ".audit-harness/reports")
        destination = inside(repo, parent / audit_id)
        paths = {
            "status": "passed",
            "markdown": str(destination / "report.md"),
            "json": str(destination / "report.json"),
        }
        if not repo.is_dir():
            raise ValueError("project directory is unavailable")
        parent.mkdir(parents=True, exist_ok=True)
        inside(repo, parent)
        staging = Path(tempfile.mkdtemp(prefix=".candidate-report-", dir=parent))
        public = {**report, "report_export": paths}
        (staging / "report.json").write_text(
            json.dumps(public, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        (staging / "report.md").write_text(renderer(public), encoding="utf-8")
        inside(repo, destination)
        if not destination.exists():
            os.replace(staging, destination)
        else:
            for name in ("report.json", "report.md"):
                inside(repo, destination / name)
            for name in ("report.json", "report.md"):
                os.replace(staging / name, destination / name)
        return paths
    except Exception:
        return {
            "status": "failed",
            "reason": "报告未能写入项目目录，请检查目录及权限；可通过 report 命令查看。",
        }
    finally:
        if staging and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
