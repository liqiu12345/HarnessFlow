"""Phase 0：JWT 登录与按 user_id 方案隔离。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch, tmp_path: Path):
    """每个测试用独立 SQLite，避免污染开发库。"""
    db_file = tmp_path / "sessions.db"
    monkeypatch.setenv("JWT_SECRET", "test-secret-at-least-32-bytes-long!!")

    import db.database as database
    from core.config import settings

    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(settings, "jwt_secret", "test-secret-at-least-32-bytes-long!!")
    database.init_db()

    from main import app

    with TestClient(app) as c:
        yield c


def _auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_seed_login_and_role_difference(client: TestClient):
    admin = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert admin.status_code == 200
    admin_token = admin.json()["access_token"]
    assert admin.json()["user"]["role"] == "admin"

    member = client.post("/api/auth/login", json={"username": "member", "password": "member123"})
    assert member.status_code == 200
    member_token = member.json()["access_token"]

    admin_users = client.get("/api/auth/users", headers=_auth_header(admin_token))
    assert admin_users.status_code == 200
    assert len(admin_users.json()["items"]) >= 2

    member_users = client.get("/api/auth/users", headers=_auth_header(member_token))
    assert member_users.status_code == 200
    assert len(member_users.json()["items"]) == 1
    assert member_users.json()["items"][0]["username"] == "member"


def test_session_isolation_between_users(client: TestClient):
    a = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()
    b = client.post("/api/auth/login", json={"username": "member", "password": "member123"}).json()

    created = client.post(
        "/api/session/save",
        headers=_auth_header(a["access_token"]),
        json={"session_data": {"viewState": "form", "entryMode": "structured"}},
    )
    assert created.status_code == 200
    session_id = created.json()["id"]

    ok = client.get(f"/api/session/{session_id}", headers=_auth_header(a["access_token"]))
    assert ok.status_code == 200

    denied = client.get(f"/api/session/{session_id}", headers=_auth_header(b["access_token"]))
    assert denied.status_code == 404

    list_b = client.get("/api/session/list", headers=_auth_header(b["access_token"]))
    assert list_b.status_code == 200
    assert all(item["id"] != session_id for item in list_b.json()["items"])
