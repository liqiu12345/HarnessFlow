"""Owner-confirmed target grants, scoped to one controller-owned audit record."""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

from app.core.exceptions import InvalidInputError
from app.environments.security import EnvironmentError, TargetTransport
from app.security.files import SecurityError
from app.utils.time import utc_now


def canonical_target(value):
    try:
        TargetTransport.path(urlsplit(value))
        url = httpx.URL(value)
        TargetTransport.path(url)
    except (httpx.InvalidURL, ValueError, EnvironmentError):
        raise InvalidInputError("测试服务地址格式或路径无效，请重新确认") from None
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise InvalidInputError("请使用不包含凭证、查询参数或 fragment 的 HTTP(S) 测试地址")
    return str(url).rstrip("/")


def host_networks(addresses):
    if not addresses or len(addresses) > 16:
        raise SecurityError("invalid target address binding")
    networks = []
    for address in addresses:
        ip = ipaddress.ip_address(address)
        mapped = getattr(ip, "ipv4_mapped", None)
        if (
            ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or (mapped and (mapped.is_link_local or mapped.is_multicast or mapped.is_unspecified))
        ):
            raise SecurityError("不允许访问链路本地、元数据、多播或未指定地址")
        networks.append(f"{ip}/{ip.max_prefixlen}")
    return networks


async def issue_target_authorization(
    environment, confirmed_target, principal, *, project_id, audit_id=None
):
    """Only the local credential holder can acknowledge an explicit target."""
    if principal != "local_cli":
        raise InvalidInputError("测试地址授权只能由本地 CLI 确认，浏览器或项目配置不能扩大权限")
    if environment.mode != "existing":
        raise InvalidInputError("只有已有测试环境需要本次任务地址授权")
    target = canonical_target(environment.base_url)
    if canonical_target(confirmed_target) != target:
        raise InvalidInputError("已确认地址与实际运行环境不一致，请重新确认后提交")
    url = httpx.URL(target)
    try:
        literal = ipaddress.ip_address(url.host)
        addresses = [str(literal)]
    except ValueError:
        try:
            records = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(url.host, url.port, type=socket.SOCK_STREAM),
                3,
            )
            addresses = sorted({item[4][0] for item in records})
        except (OSError, TimeoutError):
            raise InvalidInputError(
                "无法解析已确认的测试服务地址，请检查地址或网络后重试"
            ) from None
    try:
        networks = host_networks(addresses)
    except SecurityError as exc:
        raise InvalidInputError(str(exc)) from None
    return {
        "version": 1,
        "source": "local_cli_confirmation",
        "audit_id": audit_id,
        "project_id": project_id,
        "base_url": target,
        "addresses": addresses,
        "allowed_networks": networks,
        "confirmed_at": utc_now().isoformat(),
    }


def task_target_policy(settings, job, environment):
    """Never derive a running task's grant from project files or request labels."""
    grant = (job.summary or {}).get("target_authorization")
    if not grant:
        if (job.request_json or {}).get("confirmed_target"):
            raise SecurityError("本次任务的地址授权记录缺失，不能执行或恢复")
        return settings.environment_allowed_targets, settings.environment_allowed_networks
    if (
        grant.get("version") != 1
        or grant.get("source") != "local_cli_confirmation"
        or grant.get("audit_id") != job.id
        or grant.get("project_id") != job.project_id
        or grant.get("base_url") != canonical_target(environment.base_url)
    ):
        raise SecurityError("本次任务与地址授权记录不匹配，不能执行或恢复")
    return [grant["base_url"]], host_networks(grant.get("addresses", []))
