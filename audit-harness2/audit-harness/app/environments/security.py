"""Fail-closed target policy and DNS-pinned HTTP transport."""

import asyncio
import ipaddress
import json
import logging
import os
import socket
from urllib.parse import unquote

import httpx


class EnvironmentError(Exception):
    pass


class TargetPolicyError(httpx.RequestError):
    """A target was rejected by policy; never treat this as transient connectivity."""


class Redactor:
    def __init__(self, values=()):
        self.values = {str(v) for v in values if v}

    def clean(self, value):
        if isinstance(value, dict):
            return {k: self.clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        if isinstance(value, str):
            for secret in sorted(self.values, key=len, reverse=True):
                value = value.replace(secret, "[REDACTED]")
            return value
        return value


class SecretLogFilter(logging.Filter):
    def __init__(self, redactor):
        super().__init__()
        self.redactor = redactor

    def filter(self, record):
        record.msg = self.redactor.clean(record.getMessage())
        record.args = ()
        return True


def credentials(refs, allowed, *, root=None, target=None):
    result = {}
    for header, ref in refs.items():
        if ref.startswith("local:"):
            if root is None or target is None:
                raise EnvironmentError("本机凭证需要绑定的目标地址")
            from app.security.credentials import resolve

            try:
                value = resolve(root, ref, target, header)
            except (ValueError, OSError, KeyError):
                raise EnvironmentError("本机凭证不可用或与目标地址不匹配，请重新配置") from None
        else:
            if ref not in allowed:
                raise EnvironmentError("credential reference is not allowed")
            value = os.environ.get(ref)
        if not value:
            raise EnvironmentError("credential reference is unavailable")
        result[header] = value
    return result


class TargetTransport(httpx.AsyncBaseTransport):
    def __init__(
        self, base_url, allowed_targets, *, headers=None, inner=None, allowed_networks=None
    ):
        self.base = httpx.URL(base_url)
        self.allowed = [httpx.URL(x.rstrip("/") + "/") for x in allowed_targets]
        self.networks = [ipaddress.ip_network(x) for x in (allowed_networks or [])]
        self.headers = headers or {}
        self.inner = inner or httpx.AsyncHTTPTransport(retries=0, trust_env=False)

    @staticmethod
    def origin(url):
        return url.scheme, url.host, url.port

    @staticmethod
    def path(url):
        path = url.path
        for _ in range(4):
            decoded = unquote(path)
            if decoded == path:
                break
            path = decoded
        if "\\" in path or any(p in {".", ".."} for p in path.split("/")):
            raise EnvironmentError("unsafe target path")
        return path

    def authorize(self, url):
        if url.scheme not in {"http", "https"} or url.userinfo:
            raise EnvironmentError("target protocol or user information is not allowed")
        path = self.path(url)
        prefix = self.path(self.base).rstrip("/")
        if self.origin(url) != self.origin(self.base) or not (
            path == prefix or path.startswith(prefix + "/")
        ):
            raise EnvironmentError("request escapes the configured target")
        if not any(
            self.origin(url) == self.origin(a)
            and (
                path == self.path(a).rstrip("/") or path.startswith(self.path(a).rstrip("/") + "/")
            )
            for a in self.allowed
        ):
            raise EnvironmentError("target is not authorized by the deployment")

    async def handle_async_request(self, request):
        try:
            self.authorize(request.url)
            infos = await asyncio.get_running_loop().getaddrinfo(
                request.url.host,
                request.url.port or (443 if request.url.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
            addresses = sorted({item[4][0] for item in infos})
            if not addresses:
                raise EnvironmentError("target resolution is empty")
            # Authorization is an exact deployment-controlled origin, not a user-supplied subnet.
            # Never connect to link-local/metadata, multicast or unspecified endpoints.
            for address in addresses:
                ip = ipaddress.ip_address(address)
                if not any(
                    ip in network for network in self.networks if ip.version == network.version
                ):
                    raise EnvironmentError("resolved address is outside the allowed networks")
                if (
                    ip.is_link_local
                    or ip.is_multicast
                    or ip.is_unspecified
                    or (ip.version == 6 and ip.ipv4_mapped and ip.ipv4_mapped.is_link_local)
                ):
                    raise EnvironmentError("resolved target address is forbidden")
            host = request.url.netloc.decode()
            request.headers["Host"] = host
            for name, value in self.headers.items():
                request.headers[name] = value
            original_host = request.url.host
            request.url = request.url.copy_with(host=addresses[0])
            request.extensions["sni_hostname"] = original_host
            return await self.inner.handle_async_request(request)
        except EnvironmentError:
            raise TargetPolicyError("target authorization rejected", request=request) from None
        except OSError as exc:
            raise httpx.ConnectError(str(exc), request=request) from None

    async def aclose(self):
        await self.inner.aclose()


def write_private(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
