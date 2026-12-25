"""Workbench API, packaged pages, local sessions and CLI browser boundaries."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.routes import audits, projects
from app.cli import browser
from app.core.config import Settings
from app.db.base import Base
from app.dependencies import build_audit_service
from app.models.audit_job import AuditJob
from app.models.registered_project import RegisteredProject
from app.security.access import LocalAccess
from app.security.access_http import LocalAccessMiddleware, connect_page, router
from app.utils.time import utc_now
from app.web import pages

ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture
def web(tmp_path):
    settings = Settings(_env_file=None, local_access_root=tmp_path / "access")
    access = LocalAccess(settings.local_access_root)
    access.initialize()
    app = FastAPI()
    app.state.local_settings = settings
    app.include_router(router)
    app.include_router(pages.router)
    app.add_api_route("/local/connect", connect_page)
    app.add_api_route("/api/private", lambda: {"ok": True})
    app.add_middleware(LocalAccessMiddleware, settings=settings)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        yield client, access


def test_public_shell_assets_and_deep_links_do_not_open_api(web):
    client, _ = web
    for route in ("/ui", "/ui/", "/ui/audits/abc-123"):
        r = client.get(route)
        assert r.status_code == 200 and 'id="root"' in r.text
    assert client.get("/ui/assets/missing.js").status_code == 404
    assert client.get("/api/private").status_code == 401
    assert client.get("/api/not-a-route").status_code == 401
    assert client.get("/ui/unknown").status_code != 200
    assert client.get("/ui", headers={"Origin": "http://evil.test"}).status_code == 403


def test_missing_bundle_has_clear_503_not_an_audit_error(web, monkeypatch, tmp_path):
    monkeypatch.setattr(pages, "STATIC", tmp_path / "missing")
    client, _ = web
    assert client.get("/ui").status_code == 503
    assert "已有 CLI 审计仍可使用" in client.get("/ui").text


def test_refresh_recovers_csrf_from_same_origin_browser_session(web):
    client, access = web
    token = access.bootstrap()
    assert (
        client.post(
            "/api/v1/local/session", json={"bootstrap_token": token}, headers={"Origin": ORIGIN}
        ).status_code
        == 200
    )
    response = client.get("/api/v1/local/session", headers={"Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200 and response.json()["data"]["csrf_token"]
    assert (
        client.get("/api/v1/local/session", headers={"Sec-Fetch-Site": "cross-site"}).status_code
        == 403
    )
    assert client.get("/api/private", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


@pytest.mark.parametrize("option", ["no_browser", "no_input", "json"])
def test_automatic_open_respects_script_flags(monkeypatch, option):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(browser.sys, "platform", "darwin")
    assert not browser.automatic(SimpleNamespace(**{option: True}))
    assert browser.automatic(SimpleNamespace(detach=True))


def test_browser_handshake_has_no_query_credentials_and_failure_is_independent(monkeypatch, capsys):
    calls = []
    client = SimpleNamespace(
        server=ORIGIN, _request=lambda *a: {"bootstrap_token": "private-invitation"}
    )
    monkeypatch.setattr(browser.webbrowser, "open", lambda url, **kw: calls.append(url) or True)
    assert browser.open_workbench(client, "audit-123")["opened"]
    url = urlsplit(calls[0])
    assert not url.query and parse_qs(url.fragment)["next"] == ["/ui/audits/audit-123"]
    assert "private-invitation" not in capsys.readouterr().err

    def fail(*args, **kwargs):
        raise RuntimeError("private-invitation")

    monkeypatch.setattr(browser.webbrowser, "open", fail)
    assert not browser.open_workbench(client, "audit-123")["opened"]
    assert "private-invitation" not in capsys.readouterr().err


async def test_project_options_and_task_filter_count_and_history(tmp_path):
    settings = Settings(
        _env_file=None,
        audit_repo_root=tmp_path / "allowed",
        workspace_root=tmp_path / "jobs",
        local_access_root=tmp_path / "access",
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            for pid, path in [
                ("a", "allowed/a"),
                ("b", "allowed/b"),
                ("out", "allowed-elsewhere/x"),
            ]:
                db.add(
                    RegisteredProject(
                        project_id=pid,
                        name="Project " + pid,
                        last_path=str(tmp_path / path),
                        root_commits=[],
                        created_at=utc_now(),
                    )
                )
            for name, pid, state in [
                ("1", "a", "passed"),
                ("2", "a", "running"),
                ("3", "b", "passed"),
                ("4", "out", "passed"),
            ]:
                db.add(
                    AuditJob(
                        id=name,
                        project_id=pid,
                        repo=str(
                            tmp_path / ("allowed-elsewhere/x" if pid == "out" else "allowed/" + pid)
                        ),
                        requester_id="cli",
                        audit_mode="change",
                        api_document_hash="x",
                        startup_command="",
                        service_port=0,
                        profile="python-basic",
                        sandbox_image="test",
                        status=state,
                        created_at=utc_now(),
                        updated_at=utc_now(),
                        summary={"gate_status": "inconclusive"} if name == "1" else {},
                        request_json={"source_scope": "commit"} if name == "1" else None,
                    )
                )
            await db.commit()
            options = await projects.list_projects(db, settings, limit=1, offset=0)
            assert options.data["total"] == 2 and len(options.data["items"]) == 1
            next_page = await projects.list_projects(db, settings, limit=1, offset=1)
            assert next_page.data["items"] != options.data["items"]
            assert set(options.data["items"][0]) == {"project_id", "name", "baseline_audit_id"}
            service = build_audit_service(db, settings)
            jobs, total = await service.list(project_id="a", status="passed", limit=1, offset=0)
            assert total == 1 and [j.id for j in jobs] == ["1"]
            response = await audits.list_audits(
                service, project_id="a", requester_id=None, status=None, limit=20, offset=0
            )
            assert response.data.total == 2
            item = next(i for i in response.data.items if i.audit_id == "1")
            assert (
                item.project_name == "Project a"
                and item.source_scope == "commit"
                and item.gate_status == "inconclusive"
            )
            historical = next(i for i in response.data.items if i.audit_id == "2")
            detail = await audits.get_audit_report("2", service)
            assert historical.source_scope is None
            assert historical.gate_status == detail.data.quality["gate"]["status"]
            assert historical.delivery_verdict == detail.data.quality["readable"]["verdict"]
            all_jobs, count = await service.list()
            assert count == 3 and len(all_jobs) == 3
            status = await audits.get_audit("1", service)
            assert status.data.project_id == "a"
    finally:
        await engine.dispose()
