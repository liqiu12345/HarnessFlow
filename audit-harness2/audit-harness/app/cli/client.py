"""HTTP client used by the Audit Harness CLI."""

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class CliError(Exception):
    """Base exception for user-facing CLI failures."""

    exit_code = 1


class ApiError(CliError):
    """Raised when Harness returns a non-zero API response code."""

    exit_code = 1

    def __init__(self, code: int | str, msg: str) -> None:
        """Store API error code and message."""
        self.code = code
        self.msg = msg
        super().__init__(f"code: {code}\nmsg: {msg}")


class HttpRequestError(CliError):
    """Raised when the CLI cannot reach the Harness HTTP service."""

    exit_code = 3


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class HarnessHttpClient:
    """Small standard-library HTTP client for Harness API calls."""

    def __init__(self, server: str, timeout: int = 30, access_root=None) -> None:
        """Create a client for one Harness server."""
        from app.core.config import get_settings
        from app.security.access import local_url

        try:
            self.server = local_url(server)
        except ValueError as exc:
            raise HttpRequestError(str(exc)) from None
        self.access_root = access_root or get_settings().local_access_root
        self.timeout = timeout

    def create_audit(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create an audit task."""
        return self._request("POST", "/api/v1/audits", payload)

    def project_environment(self, project_id, environment=None):
        return self._request(
            "PUT" if environment is not None else "GET",
            f"/api/v1/projects/{quote(project_id, safe='')}/environment",
            environment,
        )

    def cancel_audit(self, audit_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/audits/{quote(audit_id, safe='')}/cancel")

    def get_status(self, audit_id: str) -> dict[str, Any]:
        """Fetch task status."""
        return self._request("GET", f"/api/v1/audits/{quote(audit_id)}")

    def get_report(self, audit_id: str) -> dict[str, Any]:
        """Fetch structured audit report."""
        return self._request("GET", f"/api/v1/audits/{quote(audit_id)}/report")

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """Send one JSON request and unwrap the standard API response."""
        body = None
        from app.security.access import LocalAccess

        try:
            credential = LocalAccess(self.access_root).token()
        except (OSError, ValueError, KeyError):
            raise HttpRequestError(
                "local credential unavailable; run audit-harness auth init"
            ) from None
        headers = {"Accept": "application/json", "Authorization": "Bearer " + credential}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(
            f"{self.server}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(
                request, timeout=timeout or self.timeout
            ) as response:
                raw = response.read().decode("utf-8")
        except HTTPError as exc:
            try:
                envelope = json.loads(exc.read(8192))
            except (ValueError, OSError):
                envelope = {}
            if (
                isinstance(envelope, dict)
                and isinstance(envelope.get("code"), int)
                and isinstance(envelope.get("msg"), str)
                and envelope["msg"]
            ):
                raise ApiError(envelope.get("code", exc.code), envelope["msg"]) from None
            raise HttpRequestError(f"HTTP {exc.code}: local request rejected") from None
        except URLError as exc:
            raise HttpRequestError(str(exc.reason)) from exc
        except OSError as exc:
            raise HttpRequestError(str(exc)) from exc
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HttpRequestError("invalid JSON response") from exc
        if envelope.get("code", 0) != 0:
            raise ApiError(envelope.get("code"), envelope.get("msg", "request failed"))
        return envelope.get("data") or {}

    def register_project(self, repo, name=None):
        return self._request(
            "POST", "/api/v1/projects", {"name": name or repo.name, "repo": str(repo)}
        )

    def prepare_project(self, project_id, payload):
        return self._request(
            "POST", f"/api/v1/projects/{quote(project_id, safe='')}/prepare", payload, timeout=120
        )

    def latest(self, project_id):
        return self._request("GET", f"/api/v1/projects/{quote(project_id, safe='')}/latest")

    def events(self, audit_id):
        return self._request("GET", f"/api/v1/audits/{quote(audit_id, safe='')}/events")

    def artifact(self, audit_id, kind="report_markdown"):
        return self._request(
            "GET", f"/api/v1/audits/{quote(audit_id, safe='')}/artifacts/{quote(kind, safe='')}"
        )
