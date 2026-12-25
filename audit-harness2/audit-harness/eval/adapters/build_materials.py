"""Build the frozen Topic 1 review labels and delivery fixtures.

The script copies nothing from the network. Benchmark sources must already sit
in eval/sources/owasp_python. It rewrites datasets and fixtures from those
sources so the same command can rebuild the exam without changing answers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = ROOT / "eval" / "sources" / "owasp_python"
CUSTOM_ROOT = ROOT / "eval" / "sources" / "custom"
FIXTURE_ROOT = ROOT / "eval" / "fixtures" / "projects"

COMMIT = "f1291485808b66e20ddb6b01b10dc71b3df8c8ba"
RULE_MAP = {
    "codeinj": ["PY-SEC-002"],
    "cmdi": ["PY-SEC-004"],
    "sqli": ["PY-SEC-005"],
    "hardcoded_secret": ["PY-SEC-001"],
    "missing_timeout": ["PY-REL-001"],
    "swallowed_exception": ["PY-REL-002"],
    "tls_verify_disabled": ["PY-SEC-006"],
    "long_function": ["PY-MAINT-001"],
}
UNCOVERED = {
    "pathtraver": 168,
    "xpathi": 186,
    "xxe": 28,
    "weakrand": 326,
    "hash": 151,
    "securecookie": 39,
    "redirect": 34,
    "trustbound": 37,
    "ldapi": 29,
    "deserialization": 54,
    "xss": 89,
}

REQUIREMENTS = "fastapi==0.115.6\nuvicorn==0.34.0\n"
PROJECT_CONFIG = {
    "version": 1,
    "runtime": {"language": "python", "version": "3.11"},
    "dependency": {"type": "python", "manifest": "requirements.txt"},
    "startup": {
        "command": "python -m uvicorn app:app --host 0.0.0.0 --port 8000",
        "port": 8000,
    },
    "checks": [{"name": "syntax", "command": "python -m compileall -q app.py"}],
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_json(path: Path, payload: object) -> None:
    write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def custom_sources() -> None:
    long_lines = "\n".join(f"    value = value + {index}" for index in range(1, 82))
    files = {
        "c01.py": 'api_key = "abcdefghij"\n',
        "c02.py": 'display_label = "abcdefghij"\napi_key = "short"\n',
        "c03.py": (
            "import requests\n\n\ndef fetch():\n"
            '    return requests.get("http://example.invalid/health")\n'
        ),
        "c04.py": (
            "import requests\n\n\ndef fetch():\n"
            '    return requests.get("http://example.invalid/health", timeout=2)\n'
        ),
        "c05.py": (
            "def run():\n    try:\n        int(\"x\")\n"
            "    except Exception:\n        pass\n"
        ),
        "c06.py": (
            "def run():\n    try:\n        int(\"x\")\n"
            "    except ValueError:\n        return None\n"
        ),
        "c07.py": (
            "import requests\n\n\ndef fetch():\n"
            "    return requests.get(\n"
            '        "http://example.invalid/health", timeout=2, verify=False\n'
            "    )\n"
        ),
        "c08.py": (
            "import requests\n\n\ndef fetch():\n"
            "    return requests.get(\n"
            '        "http://example.invalid/health", timeout=2, verify=True\n'
            "    )\n"
        ),
        "c09.py": f"def workflow():\n    value = 0\n{long_lines}\n    return value\n",
        "c10.py": "def workflow():\n    value = 1\n    return value\n",
        "d01.py": "def run():\n    exec(\"1\")\n",
        "d02.py": "def run():\n    return 1\n",
    }
    for name, content in files.items():
        write(CUSTOM_ROOT / name, content)


def review_dataset() -> None:
    selected = json.loads((SOURCE_ROOT / "selected.json").read_text(encoding="utf-8"))
    cases = []
    labels = []
    for item in selected:
        relative = f"eval/sources/owasp_python/testcode/{item['name']}.py"
        case_id = f"owasp_{item['name']}"
        cases.append(
            {
                "case_id": case_id,
                "family_id": f"owasp_{item['category']}",
                "split": "test",
                "source": "owasp_python",
                "source_ref": f"{COMMIT}:{item['name']}",
                "language": "python",
                "source_files": [relative],
                "label_scope": [item["category"]],
                "measurement_group": "in_scope",
                "expected_safe": not item["vulnerable"],
                "sha256": item["sha256"],
            }
        )
        labels.append(
            {
                "case_id": case_id,
                "category": item["category"],
                "cwe": item["cwe"],
                "expected_safe": not item["vulnerable"],
                "expected_rules": RULE_MAP[item["category"]],
                "evidence_ref": "eval/labels/owasp_python_expected_subset.csv",
            }
        )
    custom_cases = [
        ("custom_secret", "c01.py", "hardcoded_secret", False, "test", "custom_secret"),
        ("custom_secret_safe", "c02.py", "hardcoded_secret", True, "test", "custom_secret"),
        ("custom_timeout", "c03.py", "missing_timeout", False, "test", "custom_timeout"),
        ("custom_timeout_safe", "c04.py", "missing_timeout", True, "test", "custom_timeout"),
        ("custom_swallow", "c05.py", "swallowed_exception", False, "test", "custom_swallow"),
        ("custom_swallow_safe", "c06.py", "swallowed_exception", True, "test", "custom_swallow"),
        ("custom_tls", "c07.py", "tls_verify_disabled", False, "test", "custom_tls"),
        ("custom_tls_safe", "c08.py", "tls_verify_disabled", True, "test", "custom_tls"),
        ("custom_long", "c09.py", "long_function", False, "test", "custom_long"),
        ("custom_long_safe", "c10.py", "long_function", True, "test", "custom_long"),
        ("dev_exec", "d01.py", "codeinj", False, "dev", "dev_exec"),
        ("dev_exec_safe", "d02.py", "codeinj", True, "dev", "dev_exec"),
    ]
    for case_id, filename, category, safe, split, family in custom_cases:
        relative = f"eval/sources/custom/{filename}"
        cases.append(
            {
                "case_id": case_id,
                "family_id": family,
                "split": split,
                "source": "custom",
                "source_ref": filename,
                "language": "python",
                "source_files": [relative],
                "label_scope": [category],
                "measurement_group": "in_scope",
                "expected_safe": safe,
                "sha256": sha256(ROOT / relative),
            }
        )
        labels.append(
            {
                "case_id": case_id,
                "category": category,
                "cwe": None,
                "expected_safe": safe,
                "expected_rules": RULE_MAP[category],
                "evidence_ref": "eval/labels/rule_map.json",
            }
        )
    dataset = {
        "schema_version": "1.0",
        "dataset_version": "review_v1",
        "suite": "review",
        "rule_map": "eval/labels/rule_map.json",
        "uncovered_categories": UNCOVERED,
        "cases": cases,
    }
    write_json(ROOT / "eval" / "datasets" / "review_v1.json", dataset)
    write_json(ROOT / "eval" / "labels" / "review_v1.json", {"dataset_version": "review_v1", "labels": labels})
    write_json(ROOT / "eval" / "labels" / "rule_map.json", RULE_MAP)
    subset = SOURCE_ROOT / "selected.json"
    rows = ["# test name, category, real vulnerability, cwe"]
    for item in json.loads(subset.read_text(encoding="utf-8")):
        rows.append(
            f"{item['name']},{item['category']},{str(item['vulnerable']).lower()},{item['cwe']}"
        )
    write(ROOT / "eval" / "labels" / "owasp_python_expected_subset.csv", "\n".join(rows) + "\n")
    write_json(
        ROOT / "eval" / "sources" / "owasp_python.lock.json",
        {
            "name": "OWASP Benchmark for Python",
            "repository": "https://github.com/OWASP-Benchmark/BenchmarkPython",
            "commit": COMMIT,
            "license": "GPL-3.0",
            "expected_results": "expectedresults-0.1.csv",
            "copied_categories": {"codeinj": 53, "cmdi": 20, "sqli": 16},
            "uncovered_categories": UNCOVERED,
            "selected_sha256": sha256(subset),
        },
    )


def project_files(directory: Path, app: str, api: str, startup: str | None = None) -> None:
    config = json.loads(json.dumps(PROJECT_CONFIG))
    if startup:
        config["startup"]["command"] = startup
    write(directory / "app.py", app)
    write(directory / "requirements.txt", REQUIREMENTS)
    write(directory / "API.md", api)
    write(directory / ".audit-harness" / "project.json", json.dumps(config, indent=2) + "\n")
    write(directory / ".audit-harness" / "PROJECT.md", "评测样例。\n")


SESSION_API = """# 方案管理

## POST /sessions

请求体为 `{"title": string}`。成功返回 201 和 `{"id": number, "title": string}`。创建后可以用返回的 id 读到同一标题。

## GET /sessions/{id}

资源存在时返回 200 和 `{"id": number, "title": string}`。不存在时返回 404。

## PATCH /sessions/{id}

请求体为 `{"title": string}`。成功返回 200。之后读取同一 id，标题必须是新标题。

## DELETE /sessions/{id}

成功返回 200。之后读取同一 id 必须返回 404。
"""

SESSION_COMMON = '''
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()
DB_PATH = Path("/tmp/audit-eval-sessions.db")


class SessionBody(BaseModel):
    title: str


def connect():
    connection = sqlite3.connect(DB_PATH)
    connection.execute(
        "create table if not exists sessions (id integer primary key, title text)"
    )
    return connection


def read_row(session_id: int):
    connection = connect()
    row = connection.execute(
        "select id, title from sessions where id = ?",
        (session_id,),
    ).fetchone()
    connection.close()
    if row is None:
        raise HTTPException(status_code=404, detail="missing")
    return {"id": row[0], "title": row[1]}
'''


def session_apps() -> dict[str, str]:
    correct = SESSION_COMMON + '''

@app.post("/sessions", status_code=201)
def create_session(body: SessionBody):
    connection = connect()
    cursor = connection.execute(
        "insert into sessions (title) values (?)",
        (body.title,),
    )
    connection.commit()
    created = {"id": cursor.lastrowid, "title": body.title}
    connection.close()
    return created


@app.get("/sessions/{session_id}")
def read_session(session_id: int):
    return read_row(session_id)


@app.patch("/sessions/{session_id}")
def update_session(session_id: int, body: SessionBody):
    read_row(session_id)
    connection = connect()
    connection.execute(
        "update sessions set title = ? where id = ?",
        (body.title, session_id),
    )
    connection.commit()
    connection.close()
    return read_row(session_id)


@app.delete("/sessions/{session_id}")
def delete_session(session_id: int):
    read_row(session_id)
    connection = connect()
    connection.execute("delete from sessions where id = ?", (session_id,))
    connection.commit()
    connection.close()
    return {"ok": True}
'''
    missing = SESSION_COMMON + '''

@app.post("/sessions", status_code=201)
def create_session(body: SessionBody):
    return {"id": 1, "title": body.title}


@app.get("/sessions/{session_id}")
def read_session(session_id: int):
    return read_row(session_id)


@app.patch("/sessions/{session_id}")
def update_session(session_id: int, body: SessionBody):
    read_row(session_id)
    connection = connect()
    connection.execute(
        "update sessions set title = ? where id = ?",
        (body.title, session_id),
    )
    connection.commit()
    connection.close()
    return read_row(session_id)


@app.delete("/sessions/{session_id}")
def delete_session(session_id: int):
    read_row(session_id)
    connection = connect()
    connection.execute("delete from sessions where id = ?", (session_id,))
    connection.commit()
    connection.close()
    return {"ok": True}
'''
    ignored = SESSION_COMMON + '''

@app.post("/sessions", status_code=201)
def create_session(body: SessionBody):
    connection = connect()
    cursor = connection.execute(
        "insert into sessions (title) values (?)",
        (body.title,),
    )
    connection.commit()
    created = {"id": cursor.lastrowid, "title": body.title}
    connection.close()
    return created


@app.get("/sessions/{session_id}")
def read_session(session_id: int):
    return read_row(session_id)


@app.patch("/sessions/{session_id}")
def update_session(session_id: int, body: SessionBody):
    current = read_row(session_id)
    return {"id": current["id"], "title": body.title}


@app.delete("/sessions/{session_id}")
def delete_session(session_id: int):
    read_row(session_id)
    connection = connect()
    connection.execute("delete from sessions where id = ?", (session_id,))
    connection.commit()
    connection.close()
    return {"ok": True}
'''
    visible = SESSION_COMMON + '''

@app.post("/sessions", status_code=201)
def create_session(body: SessionBody):
    connection = connect()
    cursor = connection.execute(
        "insert into sessions (title) values (?)",
        (body.title,),
    )
    connection.commit()
    created = {"id": cursor.lastrowid, "title": body.title}
    connection.close()
    return created


@app.get("/sessions/{session_id}")
def read_session(session_id: int):
    return read_row(session_id)


@app.patch("/sessions/{session_id}")
def update_session(session_id: int, body: SessionBody):
    read_row(session_id)
    connection = connect()
    connection.execute(
        "update sessions set title = ? where id = ?",
        (body.title, session_id),
    )
    connection.commit()
    connection.close()
    return read_row(session_id)


@app.delete("/sessions/{session_id}")
def delete_session(session_id: int):
    read_row(session_id)
    return {"ok": True}
'''
    return {
        "correct": correct,
        "save_not_persisted": missing,
        "update_ignored": ignored,
        "delete_still_visible": visible,
    }


ASYNC_API = """# 异步文档生成

## POST /jobs

请求体为 `{"prompt": string}`。返回 201 和任务标识。任务最终状态只能是 completed 或 failed。

## GET /jobs/{job_id}

返回 `job_id`、`status` 和 `result`。completed 必须带有与请求 prompt 相同的 result。failed 的 result 为空，且不能继续保持 running。结果不能属于其他任务。
"""


def async_apps() -> dict[str, str]:
    base = '''
import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()
JOBS = {}


class JobBody(BaseModel):
    prompt: str
'''
    variants = {
        "correct": '''
@app.post("/jobs", status_code=201)
def create_job(body: JobBody):
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"job_id": job_id, "status": "completed", "result": body.prompt}
    return JOBS[job_id]


@app.get("/jobs/{job_id}")
def read_job(job_id: str):
    item = JOBS.get(job_id)
    if item is None:
        raise HTTPException(status_code=404, detail="missing")
    return item
''',
        "missing_result": '''
@app.post("/jobs", status_code=201)
def create_job(body: JobBody):
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"job_id": job_id, "status": "completed", "result": None}
    return JOBS[job_id]


@app.get("/jobs/{job_id}")
def read_job(job_id: str):
    item = JOBS.get(job_id)
    if item is None:
        raise HTTPException(status_code=404, detail="missing")
    return item
''',
        "stuck_running": '''
@app.post("/jobs", status_code=201)
def create_job(body: JobBody):
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"job_id": job_id, "status": "running", "result": None}
    return JOBS[job_id]


@app.get("/jobs/{job_id}")
def read_job(job_id: str):
    item = JOBS.get(job_id)
    if item is None:
        raise HTTPException(status_code=404, detail="missing")
    return item
''',
        "wrong_task": '''
@app.post("/jobs", status_code=201)
def create_job(body: JobBody):
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"job_id": job_id, "status": "completed", "result": "other-task"}
    return JOBS[job_id]


@app.get("/jobs/{job_id}")
def read_job(job_id: str):
    item = JOBS.get(job_id)
    if item is None:
        raise HTTPException(status_code=404, detail="missing")
    return item
''',
    }
    return {name: base + body for name, body in variants.items()}


SSE_API = """# SSE 内容生成

## GET /stream

成功时先发送 `{"type":"content","text":"hello"}`，再发送 `{"type":"done"}`。

## GET /stream?mode=fail

模型失败时只发送 `{"type":"error","text":"failed"}`，不能再发送成功结束事件。
"""


def sse_apps() -> dict[str, str]:
    head = '''
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()


def stream(chunks):
    def generate():
        for chunk in chunks:
            yield "data: " + chunk + "\\n\\n"
    return StreamingResponse(generate(), media_type="text/event-stream")
'''
    bodies = {
        "correct": '''
@app.get("/stream")
def read_stream(request: Request):
    if request.query_params.get("mode") == "fail":
        return stream(['{"type":"error","text":"failed"}'])
    return stream(['{"type":"content","text":"hello"}', '{"type":"done"}'])
''',
        "missing_done": '''
@app.get("/stream")
def read_stream(request: Request):
    if request.query_params.get("mode") == "fail":
        return stream(['{"type":"error","text":"failed"}'])
    return stream(['{"type":"content","text":"hello"}'])
''',
        "wrong_order": '''
@app.get("/stream")
def read_stream(request: Request):
    if request.query_params.get("mode") == "fail":
        return stream(['{"type":"error","text":"failed"}'])
    return stream(['{"type":"done"}', '{"type":"content","text":"hello"}'])
''',
        "error_then_done": '''
@app.get("/stream")
def read_stream(request: Request):
    if request.query_params.get("mode") == "fail":
        return stream(['{"type":"error","text":"failed"}', '{"type":"done"}'])
    return stream(['{"type":"content","text":"hello"}', '{"type":"done"}'])
''',
    }
    return {name: head + body for name, body in bodies.items()}


ACCEPTANCE = {
    "id": "session-fixed-v1",
    "tests": [
        {
            "id": "create",
            "name": "create",
            "method": "POST",
            "path": "/sessions",
            "body": {"title": "alpha"},
            "expected_status": 201,
            "category": "chain",
            "extract": {"id": "id"},
            "assertions": [{"path": "title", "operator": "equals", "expected": "alpha"}],
        },
        {
            "id": "read_created",
            "name": "read created",
            "method": "GET",
            "path": "/sessions/{{id}}",
            "depends_on": ["create"],
            "expected_status": 200,
            "category": "chain",
            "assertions": [{"path": "title", "operator": "equals", "expected": "alpha"}],
        },
        {
            "id": "update",
            "name": "update",
            "method": "PATCH",
            "path": "/sessions/{{id}}",
            "body": {"title": "beta"},
            "depends_on": ["read_created"],
            "expected_status": 200,
            "category": "chain",
        },
        {
            "id": "read_updated",
            "name": "read updated",
            "method": "GET",
            "path": "/sessions/{{id}}",
            "depends_on": ["update"],
            "expected_status": 200,
            "category": "chain",
            "assertions": [{"path": "title", "operator": "equals", "expected": "beta"}],
        },
        {
            "id": "delete",
            "name": "delete",
            "method": "DELETE",
            "path": "/sessions/{{id}}",
            "depends_on": ["read_updated"],
            "expected_status": 200,
            "category": "chain",
        },
        {
            "id": "read_deleted",
            "name": "read deleted",
            "method": "GET",
            "path": "/sessions/{{id}}",
            "depends_on": ["delete"],
            "expected_status": 404,
            "category": "chain",
        },
    ],
}


def delivery_materials() -> None:
    versions = {
        "session_api": session_apps(),
        "async_docs": async_apps(),
        "sse_gen": sse_apps(),
    }
    docs = {"session_api": SESSION_API, "async_docs": ASYNC_API, "sse_gen": SSE_API}
    preset = {
        "save_not_persisted": ["read_created"],
        "update_ignored": ["read_updated"],
        "delete_still_visible": ["read_deleted"],
        "missing_result": ["result_present"],
        "stuck_running": ["terminal_status"],
        "wrong_task": ["result_matches_prompt"],
        "missing_done": ["done_after_content"],
        "wrong_order": ["content_before_done"],
        "error_then_done": ["fail_without_done"],
    }
    cases = []
    for project, apps in versions.items():
        for version, app in apps.items():
            directory = FIXTURE_ROOT / project / version
            project_files(directory, app, docs[project])
            if project == "session_api":
                write(
                    directory / ".audit-harness" / "tests" / "api-acceptance.json",
                    json.dumps(ACCEPTANCE, ensure_ascii=False, indent=2) + "\n",
                )
            role = "correct" if version == "correct" else "defect"
            expressible = project == "session_api"
            cases.append(
                {
                    "case_id": f"{project}_{version}",
                    "family_id": project,
                    "split": "test",
                    "project": project,
                    "version": version,
                    "role": role,
                    "source_dir": f"eval/fixtures/projects/{project}/{version}",
                    "submit_to_audit": expressible,
                    "oracle": "expressible" if expressible else "oracle_not_expressible",
                    "preset_assertions": preset.get(version, []),
                    "contract": f"eval/fixtures/projects/{project}/{version}/API.md",
                }
            )
    write_json(
        ROOT / "eval" / "datasets" / "delivery_v1.json",
        {"schema_version": "1.0", "dataset_version": "delivery_v1", "suite": "delivery", "cases": cases},
    )


def recovery_materials() -> None:
    health = '''
from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health():
    return {"status": "ok"}
'''
    slow = "import time\n\ntime.sleep(32)\n" + health
    exiting = "import sys\n\nsys.exit(1)\n" + health
    hanging = '''
import time

from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health():
    time.sleep(40)
    return {"status": "ok"}
'''
    suite = {
        "id": "recovery-health-v1",
        "tests": [
            {
                "id": "health",
                "name": "health",
                "method": "GET",
                "path": "/health",
                "expected_status": 200,
                "category": "happy_path",
                "assertions": [{"path": "status", "operator": "equals", "expected": "ok"}],
            }
        ],
    }
    api = "# 健康检查\n\n## GET /health\n\n返回 200 和 `{\"status\": \"ok\"}`。\n"
    specs = {
        "slow_start": (slow, "candidate"),
        "permanent_exit": (exiting, "permanent_control"),
        "permanent_request_timeout": (hanging, "permanent_control"),
    }
    cases = []
    for name, (app, kind) in specs.items():
        directory = FIXTURE_ROOT / "recovery" / name
        project_files(directory, app, api)
        write(
            directory / ".audit-harness" / "tests" / "api-acceptance.json",
            json.dumps(suite, indent=2) + "\n",
        )
        cases.append(
            {
                "case_id": name,
                "family_id": "recovery",
                "split": "test",
                "kind": kind,
                "source_dir": f"eval/fixtures/projects/recovery/{name}",
                "intended_categories": [
                    "DB_READY_ERROR",
                    "SERVICE_READY_ERROR",
                    "TEMP_ENV_ERROR",
                    "API_TIMEOUT_ERROR",
                ],
            }
        )
    write_json(
        ROOT / "eval" / "datasets" / "recovery_v1.json",
        {
            "schema_version": "1.0",
            "dataset_version": "recovery_v1",
            "suite": "recovery",
            "cases": cases,
            "note": "只有探测后实际分类落在四类可恢复类别中的 candidate 进入成功率分母。",
        },
    )


def experiments() -> None:
    directory = ROOT / "eval" / "experiments"
    common = {
        "schema_version": "1.0",
        "repeats": 1,
        "concurrency": 1,
        "cache": "record_only",
        "memory": {"project": "empty", "cross_project": "empty"},
    }
    specs = [
        ("review_current.json", "review_current", "review", "eval/datasets/review_v1.json", "test", [{"name": "baseline", "mode": "ast_current"}], 120),
        ("review_smoke.json", "review_smoke", "review", "eval/datasets/review_v1.json", "dev", [{"name": "baseline", "mode": "ast_current"}], 60),
        ("review_change_llm.json", "review_change_llm", "review", "eval/datasets/review_change_v1.json", "test", [{"name": "baseline", "mode": "static_on_patch"}, {"name": "llm", "mode": "change_llm"}], 120),
        ("delivery_fixed.json", "delivery_fixed", "delivery", "eval/datasets/delivery_v1.json", "test", [{"name": "fixed_suite", "mode": "fixed_suite"}], 900),
        ("delivery_generated.json", "delivery_generated", "delivery", "eval/datasets/delivery_v1.json", "test", [{"name": "document_generated", "mode": "document_generated"}], 900),
        ("recovery_current.json", "recovery_current", "recovery", "eval/datasets/recovery_v1.json", "test", [{"name": "recovery_off", "mode": "recovery_off"}, {"name": "recovery_on", "mode": "recovery_on"}], 900),
    ]
    for filename, experiment_id, suite, dataset, split, groups, timeout in specs:
        payload = {
            **common,
            "experiment_id": experiment_id,
            "suite": suite,
            "dataset": dataset,
            "split": split,
            "groups": groups,
            "timeout_seconds": timeout,
            "changed_fields": (
                ["recovery_budget"]
                if suite == "recovery"
                else ["llm_patch_review"]
                if experiment_id == "review_change_llm"
                else []
            ),
        }
        if experiment_id == "review_smoke":
            payload["smoke"] = True
            payload["case_ids"] = ["dev_exec", "dev_exec_safe"]
        if experiment_id == "review_change_llm":
            payload["requires_model"] = True
        write_json(directory / filename, payload)


def main() -> None:
    custom_sources()
    review_dataset()
    delivery_materials()
    recovery_materials()
    experiments()
    print("materials ready")


if __name__ == "__main__":
    main()
