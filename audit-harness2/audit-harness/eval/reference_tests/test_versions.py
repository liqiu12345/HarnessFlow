"""Reference checks for the twelve project versions.

These tests are the labels. They do not read audit reports.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ROOT / "eval" / "fixtures" / "projects"


def load_app(project: str, version: str):
    path = PROJECTS / project / version / "app.py"
    spec = importlib.util.spec_from_file_location(f"{project}_{version}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def session_client(version: str) -> TestClient:
    database = Path("/tmp/audit-eval-sessions.db")
    if database.exists():
        database.unlink()
    return TestClient(load_app("session_api", version).app)


def test_session_correct_round_trip():
    client = session_client("correct")
    created = client.post("/sessions", json={"title": "alpha"})
    assert created.status_code == 201
    session_id = created.json()["id"]
    assert client.get(f"/sessions/{session_id}").json()["title"] == "alpha"
    assert client.patch(f"/sessions/{session_id}", json={"title": "beta"}).status_code == 200
    assert client.get(f"/sessions/{session_id}").json()["title"] == "beta"
    assert client.delete(f"/sessions/{session_id}").status_code == 200
    assert client.get(f"/sessions/{session_id}").status_code == 404


def test_session_save_is_not_persisted():
    client = session_client("save_not_persisted")
    created = client.post("/sessions", json={"title": "alpha"})
    assert created.status_code == 201
    assert client.get(f"/sessions/{created.json()['id']}").status_code == 404


def test_session_update_is_ignored():
    client = session_client("update_ignored")
    session_id = client.post("/sessions", json={"title": "alpha"}).json()["id"]
    client.patch(f"/sessions/{session_id}", json={"title": "beta"})
    assert client.get(f"/sessions/{session_id}").json()["title"] == "alpha"


def test_session_delete_is_still_visible():
    client = session_client("delete_still_visible")
    session_id = client.post("/sessions", json={"title": "alpha"}).json()["id"]
    assert client.delete(f"/sessions/{session_id}").status_code == 200
    assert client.get(f"/sessions/{session_id}").status_code == 200


def _wait_job(client: TestClient, job_id: str):
    response = None
    for _ in range(3):
        response = client.get(f"/jobs/{job_id}")
        if response.json()["status"] in {"completed", "failed"}:
            return response
    return response


def test_async_versions_match_contract():
    expected = {
        "correct": ("completed", "alpha"),
        "missing_result": ("completed", None),
        "stuck_running": ("running", None),
        "wrong_task": ("completed", "other-task"),
    }
    for version, (status, result) in expected.items():
        client = TestClient(load_app("async_docs", version).app)
        created = client.post("/jobs", json={"prompt": "alpha"})
        body = _wait_job(client, created.json()["job_id"]).json()
        assert (body["status"], body["result"]) == (status, result)


def _events(response) -> list[dict]:
    events = []
    for block in response.text.split("\n\n"):
        if block.startswith("data: "):
            events.append(json.loads(block[len("data: ") :]))
    return events


@pytest.mark.parametrize(
    ("version", "happy", "failed"),
    [
        ("correct", ["content", "done"], ["error"]),
        ("missing_done", ["content"], ["error"]),
        ("wrong_order", ["done", "content"], ["error"]),
        ("error_then_done", ["content", "done"], ["error", "done"]),
    ],
)
def test_sse_versions_match_contract(version, happy, failed):
    client = TestClient(load_app("sse_gen", version).app)
    assert [item["type"] for item in _events(client.get("/stream"))] == happy
    assert [item["type"] for item in _events(client.get("/stream?mode=fail"))] == failed
