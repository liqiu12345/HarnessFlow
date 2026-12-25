"""Common local API boundary and minimal browser-session handshake."""

import ipaddress
import json
import re
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app.security.access import LocalAccess, local_url
from app.security.files import SecurityError

COOKIE = "audit_session"
router = APIRouter(prefix="/api/v1/local", tags=["local access"])


class Invitation(BaseModel):
    bootstrap_token: str = Field(min_length=20, max_length=512)


class LocalAccessMiddleware:
    def __init__(self, app, settings):
        self.app = app
        self.settings = settings
        self.origins = {local_url(x) for x in settings.local_allowed_origins}
        self.hosts = {x.split("://", 1)[1] for x in self.origins}
        self.access = LocalAccess(
            settings.local_access_root,
            session_seconds=settings.local_session_seconds,
            bootstrap_seconds=settings.local_bootstrap_seconds,
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        headers = {k.decode().lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        method = scope["method"]
        path = scope["path"]

        def response(status, message):
            return JSONResponse({"code": status, "msg": message, "data": None}, status_code=status)

        try:
            for key in (b"host", b"origin", b"authorization", b"cookie", b"x-csrf-token"):
                if sum(k.lower() == key for k, _ in scope.get("headers", [])) > 1:
                    raise SecurityError("duplicate access control header")
            client = (scope.get("client") or ("", 0))[0]
            if not ipaddress.ip_address(client).is_loopback:
                raise SecurityError("non-local client is not allowed")
            if headers.get("host", "").lower() not in self.hosts:
                raise SecurityError("request Host is not allowed")
            origin = headers.get("origin")
            if origin is not None and origin not in self.origins:
                raise SecurityError("request Origin is not allowed")
            # Credentials in URLs are never accepted or logged.
            keys = {
                key.lower()
                for key, _ in parse_qsl(scope.get("query_string", b"").decode(), max_num_fields=100)
            }
            if keys.intersection(
                {
                    "token",
                    "access_token",
                    "bootstrap_token",
                    "authorization",
                    "api_key",
                    "session",
                    "csrf_token",
                }
            ):
                raise SecurityError("credentials must not be sent in query parameters")
            public_ui = path in {"/ui", "/ui/"} or bool(
                re.fullmatch(r"/ui/audits/[a-zA-Z0-9-]{1,64}|/ui/assets/[a-zA-Z0-9_.-]+", path)
            )
            if (path in {"/health", "/local/connect"} or public_ui) and method in {"GET", "HEAD"}:
                principal = "public"
            elif path == "/api/v1/local/session" and method == "POST":
                if (
                    origin not in self.origins
                    or headers.get("content-type", "").split(";")[0] != "application/json"
                ):
                    raise SecurityError("browser handshake requires an allowed JSON origin")
                principal = "bootstrap"
            else:
                bearer = headers.get("authorization", "")
                if bearer.startswith("Bearer "):
                    if not self.access.valid_token(bearer[7:]):
                        await response(401, "invalid local credential")(scope, receive, send)
                        return
                    principal = "local_cli"
                else:
                    cookie = SimpleCookie()
                    cookie.load(headers.get("cookie", ""))
                    session = cookie[COOKIE].value if COOKIE in cookie else ""
                    if not self.access.valid_session(session):
                        await response(401, "local credential is required")(scope, receive, send)
                        return
                    if origin not in self.origins and not (
                        method in {"GET", "HEAD"} and headers.get("sec-fetch-site") == "same-origin"
                    ):
                        raise SecurityError(
                            "session request requires an allowed same-origin context"
                        )
                    if method not in {"GET", "HEAD"} and not self.access.valid_session(
                        session, headers.get("x-csrf-token", "")
                    ):
                        raise SecurityError("CSRF validation failed")
                    principal = "local_browser"
                if path == "/api/v1/local/bootstrap" and principal != "local_cli":
                    raise SecurityError("browser invitations require a local API credential")
            scope.setdefault("state", {})["local_principal"] = principal
        except (SecurityError, ValueError, OSError, json.JSONDecodeError, CookieError):
            await response(403, "local access denied")(scope, receive, send)
            return

        async def protected_send(message):
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; script-src 'self' 'unsafe-inline'; "
                        b"frame-ancestors 'none'",
                    ),
                ]
            await send(message)

        await self.app(scope, receive, protected_send)


def store(request):
    settings = request.app.state.local_settings
    return LocalAccess(
        settings.local_access_root,
        session_seconds=settings.local_session_seconds,
        bootstrap_seconds=settings.local_bootstrap_seconds,
    )


@router.post("/bootstrap")
def invitation(request: Request):
    return {
        "code": 0,
        "data": {
            "bootstrap_token": store(request).bootstrap(),
            "expires_in": request.app.state.local_settings.local_bootstrap_seconds,
        },
    }


@router.post("/session")
def exchange(body: Invitation, request: Request):
    try:
        session, csrf = store(request).exchange(body.bootstrap_token)
    except SecurityError:
        return JSONResponse({"code": 401, "msg": "invalid browser invitation"}, status_code=401)
    response = JSONResponse({"code": 0, "data": {"csrf_token": csrf}})
    response.set_cookie(
        COOKIE,
        session,
        httponly=True,
        samesite="strict",
        path="/",
        max_age=request.app.state.local_settings.local_session_seconds,
        secure=request.url.scheme == "https",
    )
    return response


@router.get("/session")
def session_info(request: Request):
    if (
        request.headers.get("origin") not in request.app.state.local_settings.local_allowed_origins
        and request.headers.get("sec-fetch-site") != "same-origin"
    ):
        return JSONResponse(
            {"code": 403, "msg": "explicit same-origin context required"}, status_code=403
        )
    try:
        csrf = store(request).new_csrf(request.cookies.get(COOKIE, ""))
    except SecurityError:
        return JSONResponse({"code": 401, "msg": "session unavailable"}, status_code=401)
    return {"code": 0, "data": {"csrf_token": csrf}}


@router.delete("/session")
def logout(request: Request):
    store(request).logout(request.cookies.get(COOKIE, ""))
    response = JSONResponse({"code": 0, "data": None})
    response.delete_cookie(COOKIE, path="/")
    return response


def connect_page():
    return HTMLResponse(r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>Audit 本地连接</title><meta name="referrer" content="no-referrer">
<p id="status">正在建立本地会话…</p><script>
const params=new URLSearchParams(location.hash.slice(1));
const invitation=params.get('invite') || location.hash.slice(1);
const requested=params.get('next') || '/ui';
const target=/^\/ui(?:\/audits\/[a-zA-Z0-9-]{1,64})?$/.test(requested)?requested:'/ui';
history.replaceState(null,'',location.pathname);
(async()=>{try{const r=await fetch('/api/v1/local/session',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({bootstrap_token:invitation})});
if(!r.ok)throw Error();
location.replace(target);
}catch(e){document.getElementById('status').textContent='连接无效或已失效，请从本地客户端重新打开。';}})();
</script></html>""")
