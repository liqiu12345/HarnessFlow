"""Instance-private HTTP credentials, bound to one exact target and header."""

import json
import re
import secrets

from app.security.files import private_directory, read_private, write_private
from app.security.target_authorization import canonical_target


def store(root, target, header, value):
    if not value or len(value) > 16000 or "\r" in value or "\n" in value:
        raise ValueError("凭证不能为空、包含换行或超过长度限制")
    header = header.lower()
    if header not in {"authorization", "cookie"} and not header.startswith("x-"):
        raise ValueError("凭证请求头仅支持 Authorization、Cookie 或 X-* 类型")
    if not re.fullmatch(r"[a-z0-9-]+", header):
        raise ValueError("凭证请求头格式无效")
    ref = "local:" + secrets.token_hex(16)
    directory = private_directory(root / "http-credentials")
    write_private(
        directory / (ref[6:] + ".json"),
        {
            "target": canonical_target(target),
            "header": header,
            "value": value,
        },
        exclusive=True,
    )
    return ref


def resolve(root, ref, target, header):
    if not re.fullmatch(r"local:[a-f0-9]{32}", ref):
        raise ValueError("本机凭证引用格式无效")
    item = json.loads(read_private(root / "http-credentials" / (ref[6:] + ".json")))
    if item["target"] != canonical_target(target) or item["header"] != header.lower():
        raise ValueError("凭证引用与目标地址或请求头不匹配，请重新配置")
    return item["value"]


def secret_values(root):
    directory = root / "http-credentials"
    if not directory.is_dir():
        return []
    values = []
    for path in directory.glob("*.json"):
        try:
            values.append(json.loads(read_private(path))["value"])
        except (OSError, ValueError, KeyError):
            continue
    return values
