from __future__ import annotations

import json
import re
import threading
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.paths import run_dir
from app.db.session import open_existing_session_factory
from app.repositories.run_repository import RunRepository
from app.repositories.task_repository import TaskRepository
from app.services.run_service import RunService
from app.web.store import RunStore

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_WORKSPACE = Path(__file__).resolve().parents[2] / "web-workspace"
EVAL_REPORT = Path(__file__).resolve().parents[2] / "eval" / "reports" / "latest.json"

app = FastAPI(title="Coding Harness Web", version="0.1.0")
store = RunStore(DEFAULT_WORKSPACE / ".web-ui")
_eval_lock = threading.Lock()
_eval_state = {"status": "idle", "message": ""}


class CreateRunRequest(BaseModel):
    requirement: str = Field(min_length=1)
    max_tasks: int = Field(default=1, ge=1, le=8)
    executor: str = Field(default="deepseek")
    project_name: str | None = None


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text.strip(), flags=re.UNICODE)
    cleaned = cleaned.strip("-")[:24] or "run"
    return cleaned


def _latest_run_dir(project: Path) -> Path | None:
    root = project / ".coding-agent" / "runs"
    if not root.exists():
        return None
    dirs = [p for p in root.iterdir() if p.is_dir()]
    if not dirs:
        return None
    return sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True)[0]


def _resolve_agent_run_id(meta: dict) -> str | None:
    if meta.get("agent_run_id"):
        return str(meta["agent_run_id"])
    latest = _latest_run_dir(Path(meta["path"]))
    return latest.name if latest else None


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "executor_default": settings.default_executor,
        "model": settings.openai_model,
        "workspace": str(DEFAULT_WORKSPACE),
    }


@app.post("/api/runs")
def create_run(body: CreateRunRequest) -> dict:
    DEFAULT_WORKSPACE.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = _slug(body.project_name or body.requirement)
    target = DEFAULT_WORKSPACE / f"{stamp}-{name}"
    target.mkdir(parents=True, exist_ok=False)

    web_id = str(uuid.uuid4())
    record = store.add(
        {
            "web_id": web_id,
            "run_id": web_id,
            "agent_run_id": None,
            "path": str(target),
            "requirement": body.requirement,
            "max_tasks": body.max_tasks,
            "executor": body.executor,
            "status": "RUNNING",
            "finished": False,
        }
    )

    def job() -> None:
        try:
            run = RunService().create(
                path=str(target),
                requirement=body.requirement,
                strategy=settings.default_strategy,
                max_tasks=body.max_tasks,
                output="jsonl",
                executor=body.executor,
            )
            store.update(
                web_id,
                agent_run_id=run.id,
                status=run.status,
                finished=True,
                error_message=run.error_message,
            )
        except Exception as exc:  # noqa: BLE001
            store.update(
                web_id,
                status="FAILED",
                finished=True,
                error_message=str(exc),
                traceback=traceback.format_exc(limit=8),
            )

    threading.Thread(target=job, daemon=True).start()
    return {"ok": True, "run": record}


@app.get("/api/runs")
def list_runs() -> dict:
    return {"runs": store.list()}


@app.get("/api/runs/{web_id}")
def get_run(web_id: str) -> dict:
    meta = store.get(web_id)
    if not meta:
        raise HTTPException(status_code=404, detail="run not found in web index")

    path = Path(meta["path"])
    agent_run_id = _resolve_agent_run_id(meta)
    result: dict = {"meta": meta, "agent_run_id": agent_run_id, "run": None, "tasks": []}

    if not agent_run_id:
        result["run"] = {
            "id": None,
            "status": meta.get("status", "RUNNING"),
            "error_message": meta.get("error_message"),
        }
        return result

    try:
        session_factory = open_existing_session_factory(path)
        with session_factory() as session:
            run = RunRepository(session).get(agent_run_id)
            if run:
                result["run"] = {
                    "id": run.id,
                    "status": run.status,
                    "requirement": run.requirement,
                    "total_tasks": run.total_tasks,
                    "completed_task_ids": run.completed_task_ids,
                    "failed_task_ids": run.failed_task_ids,
                    "error_message": run.error_message,
                    "executor_type": run.executor_type,
                }
                tasks = TaskRepository(session).list_by_run(agent_run_id)
                result["tasks"] = [
                    {
                        "id": t.id,
                        "title": t.title,
                        "status": t.status,
                        "order_index": t.order_index,
                    }
                    for t in tasks
                ]
            else:
                result["run"] = {
                    "id": agent_run_id,
                    "status": meta.get("status", "RUNNING"),
                    "error_message": meta.get("error_message"),
                }
    except Exception:
        result["run"] = {
            "id": agent_run_id,
            "status": meta.get("status", "RUNNING"),
            "error_message": meta.get("error_message"),
        }
    return result


@app.get("/api/runs/{web_id}/events")
def get_events(web_id: str) -> dict:
    meta = store.get(web_id)
    if not meta:
        raise HTTPException(status_code=404, detail="run not found")
    path = Path(meta["path"])
    agent_run_id = _resolve_agent_run_id(meta)
    events_file = None
    if agent_run_id:
        candidate = run_dir(path, agent_run_id) / "events.jsonl"
        if candidate.exists():
            events_file = candidate
    if events_file is None:
        latest = _latest_run_dir(path)
        if latest and (latest / "events.jsonl").exists():
            events_file = latest / "events.jsonl"
    if events_file is None:
        return {"events": []}
    lines = events_file.read_text(encoding="utf-8").splitlines()
    return {"events": [json.loads(line) for line in lines if line.strip()]}


@app.get("/api/runs/{web_id}/report")
def get_report(web_id: str) -> dict:
    meta = store.get(web_id)
    if not meta:
        raise HTTPException(status_code=404, detail="run not found")
    path = Path(meta["path"])
    agent_run_id = _resolve_agent_run_id(meta)
    report = None
    if agent_run_id:
        candidate = run_dir(path, agent_run_id) / "report.md"
        if candidate.exists():
            report = candidate
    if report is None:
        latest = _latest_run_dir(path)
        if latest and (latest / "report.md").exists():
            report = latest / "report.md"
    if report is None:
        return {"markdown": "(报告尚未生成)", "path": None}
    return {"markdown": report.read_text(encoding="utf-8"), "path": str(report)}


@app.post("/api/eval/run")
def start_eval() -> dict:
    if not _eval_lock.acquire(blocking=False):
        return {"ok": False, "message": "评测正在进行中"}
    _eval_state["status"] = "RUNNING"
    _eval_state["message"] = "评测进行中..."

    def job() -> None:
        try:
            from eval.runner import run_evaluation

            report = run_evaluation()
            _eval_state["status"] = "DONE"
            _eval_state["message"] = f"完成：{report['passed']}/{report['total']} passed"
        except Exception as exc:  # noqa: BLE001
            _eval_state["status"] = "FAILED"
            _eval_state["message"] = str(exc)
        finally:
            _eval_lock.release()

    threading.Thread(target=job, daemon=True).start()
    return {"ok": True, "message": "评测已开始"}


@app.get("/api/eval/status")
def eval_status() -> dict:
    latest = None
    if EVAL_REPORT.exists():
        latest = json.loads(EVAL_REPORT.read_text(encoding="utf-8"))
    return {"state": _eval_state, "latest": latest}


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
