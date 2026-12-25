"""Read an explicitly confirmed description path; never probe arbitrary endpoints."""

import json

import httpx

from app.analysis.openapi_index import sanitize_openapi
from app.environments.security import EnvironmentError, TargetTransport, credentials


class OpenApiUnavailable(ValueError):
    """An authorized contract could not be obtained from the service."""


async def fetch_openapi(settings, environment, path, grant):
    if (
        environment.mode != "existing"
        or not path.startswith("/")
        or path.startswith("//")
        or "?" in path
        or "#" in path
    ):
        raise ValueError("接口说明必须是已确认服务内的绝对路径，不能包含查询或外部地址")
    headers = credentials(
        environment.auth_refs,
        settings.environment_allowed_credentials,
        root=settings.local_access_root,
        target=environment.base_url,
    )
    transport = TargetTransport(
        environment.base_url,
        [grant["base_url"]],
        headers=headers,
        allowed_networks=grant["allowed_networks"],
    )
    try:
        async with httpx.AsyncClient(
            base_url=environment.base_url,
            transport=transport,
            timeout=5,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream("GET", path) as response:
                if response.status_code in {401, 403}:
                    raise OpenApiUnavailable("接口说明需要有效测试凭证，请配置或更新凭证后重试")
                if response.status_code != 200:
                    raise OpenApiUnavailable(
                        f"指定接口说明返回 HTTP {response.status_code}；"
                        "可取消此读取，使用本地源码分析"
                    )
                data = bytearray()
                async for part in response.aiter_bytes():
                    data.extend(part)
                    if len(data) > 200000:
                        raise OpenApiUnavailable("接口说明超过 200KB，请提供精简的仓库内接口说明")
        try:
            document = json.loads(data)
        except (ValueError, UnicodeError):
            raise OpenApiUnavailable("指定地址未返回有效 JSON 接口说明") from None
        if not isinstance(document, dict) or not isinstance(document.get("paths"), dict):
            raise OpenApiUnavailable("指定地址未返回 OpenAPI paths，请核对接口说明路径")
        # Descriptions/examples are untrusted data and may contain sensitive values.
        return sanitize_openapi(data, settings)
    except (httpx.HTTPError, EnvironmentError):
        raise ValueError("无法读取已确认的接口说明地址，请核对连接配置") from None
