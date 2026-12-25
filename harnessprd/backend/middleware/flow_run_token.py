"""Optional X-Flow-Run-Token HMAC lease gate (shared secret with CodingFlow)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

_PUBLIC = {"/docs", "/openapi.json", "/redoc", "/health", "/"}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def verify_flow_run_token(token: str, *, secret: str) -> dict:
    try:
        body, sig = token.split(".", 1)
    except ValueError as exc:
        raise ValueError("malformed run token") from exc
    expect = _b64url(hmac.new(secret.encode("utf-8"), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expect, sig):
        raise ValueError("invalid run token signature")
    payload = json.loads(_b64url_decode(body))
    if not str(payload.get("run_id") or ""):
        raise ValueError("run token missing run_id")
    if int(time.time()) >= int(payload.get("exp") or 0):
        raise ValueError("run token expired")
    return payload


class FlowRunTokenMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings):
        super().__init__(app)
        secret = (
            getattr(settings, "flow_run_token_secret", "")
            or getattr(settings, "flow_token", "")
            or getattr(settings, "hub_run_token_secret", "")
            or getattr(settings, "hub_token", "")
            or os.environ.get("RUN_TOKEN_SECRET", "")
            or os.environ.get("FLOW_TOKEN", "")
            or os.environ.get("HUB_TOKEN", "")
            or ""
        ).strip()
        self.secret = secret
        require = bool(getattr(settings, "flow_require_run_token", False)) or bool(
            getattr(settings, "hub_require_run_token", False)
        )
        if any(
            os.environ.get(k, "").strip().lower() in {"1", "true", "yes", "on"}
            for k in ("FLOW_REQUIRE_RUN_TOKEN", "HUB_REQUIRE_RUN_TOKEN")
        ):
            require = True
        self.require = require and bool(secret)

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.url.path in _PUBLIC:
            return await call_next(request)

        provided = (
            request.headers.get("x-flow-run-token")
            or request.headers.get("x-hub-run-token")
            or ""
        ).strip()
        if not provided:
            if self.require:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "缺少 X-Flow-Run-Token"},
                )
            return await call_next(request)

        if not self.secret:
            return await call_next(request)

        try:
            payload = verify_flow_run_token(provided, secret=self.secret)
        except ValueError as exc:
            return JSONResponse(
                status_code=401,
                content={"detail": f"无效 X-Flow-Run-Token ({exc})"},
            )
        request.state.flow_run_id = payload.get("run_id")
        return await call_next(request)
