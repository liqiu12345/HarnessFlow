from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services.run_service import RunService

ROOT = Path(__file__).resolve().parent
CASES_PATH = ROOT / "cases.json"
REPORTS_DIR = ROOT / "reports"
WORK_DIR = ROOT / "workspaces"


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _load_cases() -> list[dict[str, Any]]:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


def _check_case(project: Path, checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for check in checks:
        kind = check.get("type")
        ok = False
        detail = ""
        try:
            if kind == "file_exists":
                ok = (project / check["path"]).is_file()
                detail = f"exists={ok}"
            elif kind == "file_contains":
                text = (project / check["path"]).read_text(encoding="utf-8")
                ok = check["text"] in text
                detail = f"contains={ok}"
            elif kind == "run_python":
                proc = subprocess.run(
                    [sys.executable, str(project / check["path"])],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                output = (proc.stdout or "") + (proc.stderr or "")
                expect = check.get("expect_contains", "")
                ok = proc.returncode == 0 and expect in output
                detail = f"code={proc.returncode}; output={output.strip()[:200]}"
            else:
                detail = f"unknown check type: {kind}"
        except Exception as exc:  # noqa: BLE001
            ok = False
            detail = str(exc)
        results.append({"check": check, "ok": ok, "detail": detail})
    return results


def run_evaluation(*, executor: str | None = None) -> dict[str, Any]:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    cases = _load_cases()
    executor_name = executor or settings.default_executor
    case_reports: list[dict[str, Any]] = []
    passed = 0

    for case in cases:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        project = WORK_DIR / f"{stamp}-{case['id']}"
        project.mkdir(parents=True, exist_ok=False)
        started = time.perf_counter()
        run_status = "FAILED"
        error = None
        agent_run_id = None
        try:
            run = RunService().create(
                path=str(project),
                requirement=case["requirement"],
                strategy=settings.default_strategy,
                max_tasks=int(case.get("max_tasks") or 1),
                output="jsonl",
                executor=executor_name,
            )
            run_status = run.status
            agent_run_id = run.id
            error = run.error_message
        except Exception as exc:  # noqa: BLE001
            error = str(exc)

        check_results = _check_case(project, case.get("checks") or [])
        checks_ok = all(item["ok"] for item in check_results) if check_results else False
        case_passed = run_status == "SUCCESS" and checks_ok
        if case_passed:
            passed += 1
        case_reports.append(
            {
                "id": case["id"],
                "requirement": case["requirement"],
                "path": str(project),
                "agent_run_id": agent_run_id,
                "run_status": run_status,
                "error": error,
                "elapsed_seconds": round(time.perf_counter() - started, 2),
                "checks": check_results,
                "passed": case_passed,
            }
        )

    report = {
        "created_at": _utc_now(),
        "executor": executor_name,
        "model": settings.openai_model,
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "pass_rate": round(passed / len(cases), 4) if cases else 0.0,
        "cases": case_reports,
    }
    latest = REPORTS_DIR / "latest.json"
    stamped = REPORTS_DIR / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    latest.write_text(payload, encoding="utf-8")
    stamped.write_text(payload, encoding="utf-8")
    return report


if __name__ == "__main__":
    result = run_evaluation()
    print(json.dumps(result, ensure_ascii=False, indent=2))
