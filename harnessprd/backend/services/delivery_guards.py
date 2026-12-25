"""
交付守卫：创建 Generation Job 之前的业务规则校验。

由 api/jobs.py 在 create_job 前调用；失败直接抛 HTTPException，
避免无摘要生成 PRD、或未确认基线就生成 API Docs / Prompts。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import HTTPException


def _summary_from_session(session_data: Dict[str, Any]) -> Dict[str, Any] | None:
    """从会话镜像取出结构化需求摘要；没有或类型不对则返回 None。"""
    summary = session_data.get("requirementsSummary")
    if summary and isinstance(summary, dict):
        return summary
    return None


def assert_can_create_job(
    session_data: Dict[str, Any],
    artifact: str,
    payload: Dict[str, Any] | None = None,
) -> None:
    """
    按产物类型断言是否允许建 Job。

    - prd：payload 或 session 里必须有 requirements_summary
    - api-docs / prompts：必须已确认 PRD 基线，且 prdContent 非空
    - optimize-*：允许（优化已有文档，不强制基线）
    """
    payload = payload or {}

    if artifact == "prd":
        # 优先用本次请求体里的摘要，否则回退会话已存摘要
        summary = payload.get("requirements_summary") or _summary_from_session(session_data)
        if not summary:
            raise HTTPException(status_code=400, detail="缺少结构化需求摘要")
        return

    if artifact in ("api-docs", "prompts"):
        # 下游产物依赖「人类确认过的 PRD」作为输入
        if not session_data.get("prdBaselineConfirmed"):
            raise HTTPException(status_code=400, detail="请先确认需求基线")
        prd = (session_data.get("prdContent") or "").strip()
        if not prd:
            raise HTTPException(status_code=400, detail="PRD 内容为空")
        return

    if artifact.startswith("optimize-"):
        # 优化路径由前端保证带上原文，此处放行
        return
