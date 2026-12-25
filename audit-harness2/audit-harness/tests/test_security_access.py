import logging
import time

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.middleware.request_logging import RequestLoggingMiddleware
from app.security.access import LocalAccess
from app.security.access_http import LocalAccessMiddleware, connect_page, router
from app.security.files import SecurityError, read_private

ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture
def local(tmp_path):
    settings = Settings(
        _env_file=None,
        local_access_root=tmp_path / "access",
        local_allowed_origins=[ORIGIN],
        local_bootstrap_seconds=10,
    )
    access = LocalAccess(settings.local_access_root)
    access.initialize()
    app = FastAPI()
    app.state.local_settings = settings
    app.state.writes = 0
    app.include_router(router)
    app.add_api_route("/local/connect", connect_page)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/reports")
    def report(request: Request):
        return {"principal": request.state.local_principal}

    @app.post("/api/v1/projects")
    def create():
        app.state.writes += 1
        return {"ok": True}

    app.add_middleware(RequestLoggingMiddleware, settings=settings)
    app.add_middleware(LocalAccessMiddleware, settings=settings)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        yield client, access, app


def bearer(access):
    return {"Authorization": "Bearer " + access.token()}


def test_valid_cli_and_missing_invalid_credentials(local):
    client, access, app = local
    assert client.get("/health").json() == {"status": "ok"}
    for headers in [{}, {"Authorization": "Bearer wrong"}]:
        assert client.post("/api/v1/projects", headers=headers).status_code == 401
    assert app.state.writes == 0
    assert client.post("/api/v1/projects", headers=bearer(access)).status_code == 200
    assert app.state.writes == 1
    assert client.get("/api/v1/reports", headers=bearer(access)).json()["principal"] == "local_cli"


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.test:8000"},
        {"Origin": "http://evil.test"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:8001"},
    ],
)
def test_host_origin_and_null_origin_are_rejected_without_side_effects(local, headers):
    client, access, app = local
    assert client.post("/api/v1/projects", headers={**bearer(access), **headers}).status_code == 403
    assert app.state.writes == 0


def test_request_labels_cannot_authorize_and_values_do_not_trigger_query_filter(local):
    client, access, app = local
    assert (
        client.post(
            "/api/v1/projects", json={"requester_id": "administrator", "actor": "root"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/v1/reports?requester_id=session-project", headers=bearer(access)
        ).status_code
        == 200
    )
    assert client.get("/api/v1/reports?token=wrong", headers=bearer(access)).status_code == 403
    assert app.state.writes == 0


def test_browser_handshake_csrf_logout_and_rotation(local, caplog):
    client, access, app = local
    with caplog.at_level(logging.INFO):
        bootstrap = client.post("/api/v1/local/bootstrap", headers=bearer(access)).json()["data"][
            "bootstrap_token"
        ]
        response = client.post(
            "/api/v1/local/session", json={"bootstrap_token": bootstrap}, headers={"Origin": ORIGIN}
        )
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "SameSite=strict" in response.headers["set-cookie"]
        csrf = response.json()["data"]["csrf_token"]
        assert client.post("/api/v1/projects", headers={"Origin": ORIGIN}).status_code == 403
        assert (
            client.post(
                "/api/v1/projects", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/local/session",
                json={"bootstrap_token": bootstrap},
                headers={"Origin": ORIGIN},
            ).status_code
            == 401
        )
        assert (
            client.get("/api/v1/reports", headers={"Sec-Fetch-Site": "same-origin"}).status_code
            == 200
        )
        assert client.get("/api/v1/local/bootstrap", headers={"Origin": ORIGIN}).status_code == 403
        old = access.token()
        access.initialize(rotate=True)
        assert client.get("/api/v1/reports", headers={"Origin": ORIGIN}).status_code == 401
        assert (
            client.get("/api/v1/reports", headers={"Authorization": "Bearer " + old}).status_code
            == 401
        )
    assert bootstrap not in caplog.text
    assert csrf not in caplog.text
    assert old not in caplog.text
    assert app.state.writes == 1


def test_invitation_expiry_wrong_origin_and_cookie_do_not_create_more_invitations(
    local, monkeypatch
):
    client, access, _ = local
    nonce = client.post("/api/v1/local/bootstrap", headers=bearer(access)).json()["data"][
        "bootstrap_token"
    ]
    assert (
        client.post(
            "/api/v1/local/session",
            json={"bootstrap_token": nonce},
            headers={"Origin": "http://evil.test"},
        ).status_code
        == 403
    )
    monkeypatch.setattr("app.security.access.time.time", lambda: time.monotonic() + 10_000_000_000)
    assert (
        client.post(
            "/api/v1/local/session", json={"bootstrap_token": nonce}, headers={"Origin": ORIGIN}
        ).status_code
        == 401
    )


def test_private_permissions_and_credential_rotation(tmp_path):
    access = LocalAccess(tmp_path / "access")
    access.initialize()
    first = access.token()
    assert access.root.stat().st_mode & 0o077 == 0
    assert (access.root / "token.json").stat().st_mode & 0o077 == 0
    assert first not in (access.root / "state.json").read_text()
    access.initialize()
    assert access.token() == first
    access.initialize(rotate=True)
    assert not access.valid_token(first)
    (access.root / "token.json").chmod(0o644)
    with pytest.raises(SecurityError):
        read_private(access.root / "token.json")


def test_credential_symlink_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "access").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SecurityError):
        LocalAccess(tmp_path / "access").initialize()


def test_public_bind_is_rejected_before_server_start():
    with pytest.raises(ValueError):
        Settings(_env_file=None, local_host="0.0.0.0")
    from app.server import main

    with pytest.raises(SystemExit):
        main(["--host", "0.0.0.0"])


def test_duplicate_authorization_headers_are_rejected(local):
    client, access, app = local
    response = client.post(
        "/api/v1/projects",
        headers=[("Authorization", "Bearer " + access.token()), ("Authorization", "Bearer wrong")],
    )
    assert response.status_code == 403
    assert app.state.writes == 0
