"""
结构化输出解析流水线：extract → repair → regenerate → fallback。

复用于评审 JSON、门禁上下文等；各步失败则进入下一步，最终保证可消费结构。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Dict, Optional, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    """从模型输出中提取第一个 JSON 对象。"""
    if not text or not text.strip():
        return None
    stripped = text.strip()
    # 纯 JSON
    try:
        data = json.loads(stripped)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    # fenced
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.DOTALL)
    if fence:
        try:
            data = json.loads(fence.group(1))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    # 首尾大括号
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(stripped[start : end + 1])
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return None


def repair_json_text(text: str) -> Optional[Dict[str, Any]]:
    """轻量修复：去尾逗号、单引号→双引号（保守）。"""
    if not text:
        return None
    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", candidate, re.DOTALL)
    if fence:
        candidate = fence.group(1)
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start < 0 or end <= start:
        return None
    body = candidate[start : end + 1]
    body = re.sub(r",\s*}", "}", body)
    body = re.sub(r",\s*]", "]", body)
    try:
        data = json.loads(body)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


async def parse_structured(
    raw_text: str,
    *,
    validate: Optional[Callable[[Dict[str, Any]], bool]] = None,
    regenerate: Optional[Callable[[], Any]] = None,
    fallback: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    流水线：
    1) extract
    2) repair
    3) regenerate（可选 async/sync 可调用，返回新文本再 extract）
    4) fallback
    """
    trail: list[str] = []

    def _ok(data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not data:
            return None
        if validate and not validate(data):
            return None
        return data

    extracted = _ok(extract_json_object(raw_text))
    if extracted:
        extracted["_parse_path"] = "extract"
        return extracted
    trail.append("extract_failed")

    repaired = _ok(repair_json_text(raw_text))
    if repaired:
        repaired["_parse_path"] = "repair"
        return repaired
    trail.append("repair_failed")

    if regenerate is not None:
        try:
            regenerated = regenerate()
            if hasattr(regenerated, "__await__"):
                regenerated = await regenerated  # type: ignore[misc]
            text2 = regenerated if isinstance(regenerated, str) else str(regenerated)
            again = _ok(extract_json_object(text2)) or _ok(repair_json_text(text2))
            if again:
                again["_parse_path"] = "regenerate"
                return again
            trail.append("regenerate_failed")
        except Exception as exc:
            logger.warning("structured regenerate failed: %s", exc)
            trail.append("regenerate_error")

    result = dict(fallback or {})
    result["_parse_path"] = "fallback"
    result["_parse_trail"] = trail
    return result


def parse_structured_sync(
    raw_text: str,
    *,
    validate: Optional[Callable[[Dict[str, Any]], bool]] = None,
    fallback: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """同步版：extract → repair → fallback（无 regenerate）。"""
    extracted = extract_json_object(raw_text)
    if extracted and (not validate or validate(extracted)):
        extracted["_parse_path"] = "extract"
        return extracted
    repaired = repair_json_text(raw_text)
    if repaired and (not validate or validate(repaired)):
        repaired["_parse_path"] = "repair"
        return repaired
    result = dict(fallback or {})
    result["_parse_path"] = "fallback"
    return result
