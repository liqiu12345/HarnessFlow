"""
Generation Job API。

主路径（推荐）：
1. POST /api/jobs 创建任务并 schedule_job
2. WS / WS 订阅进度（Phase 1）；SSE /stream 短暂兼容

与 /api/conversation/*-stream 的区别：Job 可断线重连，草稿落库，支持冲突检测。
"""

import asyncio
import json
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from api.deps import assert_session_owner, get_current_user
from api.schemas import CreateJobRequest, JobDetailResponse, CreateJobResponse
from services.job_bus import subscribe, unsubscribe  # 进程内事件队列
from services.job_service import JobConflictError, create_job, get_job, request_cancel
from services.job_runner import schedule_job  # 后台 asyncio 执行生成

router = APIRouter(prefix="/api/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)

# 禁止代理缓冲，保证 SSE 实时推到浏览器
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}


def _job_to_response(job: Dict[str, Any]) -> JobDetailResponse:
    """DB/内存 Job dict → API 响应模型。"""
    return JobDetailResponse(
        id=job["id"],
        session_id=job["session_id"],
        artifact=job["artifact"],
        status=job["status"],
        phase=job["phase"],
        draft_content=job.get("draft_content") or "",
        review=job.get("review"),
        result=job.get("result"),
        error=job.get("error"),
    )


def _assert_job_owner(job: Dict[str, Any], user: Dict[str, Any]) -> None:
    """通过 Job 关联的 session 校验归属。"""
    assert_session_owner(job["session_id"], user)


def _build_snapshot_event(job: Dict[str, Any]) -> Dict[str, Any]:
    """SSE 首包：让晚订阅的客户端立刻对齐当前草稿与阶段。"""
    return {
        "type": "snapshot",
        "status": job["status"],
        "phase": job["phase"],
        "artifact": job["artifact"],
        "draft_content": job.get("draft_content") or "",
        "review": job.get("review"),
    }


def _sse_line(event: Dict[str, Any]) -> str:
    """编码单条 SSE data 行（UTF-8 JSON）。"""
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.post("", response_model=CreateJobResponse)
async def api_create_job(request: CreateJobRequest, user=Depends(get_current_user)):
    """创建 Job：先守卫，再入库，再调度 runner。"""
    from services.delivery_guards import assert_can_create_job
    from services.session_service import load_session_data_raw

    assert_session_owner(request.session_id, user)

    # 方案必须存在
    try:
        session_data = load_session_data_raw(request.session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="方案不存在") from exc

    # 业务规则：摘要 / 基线等
    assert_can_create_job(session_data, request.artifact, request.payload)

    try:
        job_id = create_job(
            request.session_id,
            request.artifact,
            request.payload,
            user_id=user["id"],
        )
    except JobConflictError as exc:
        # 同组产物已有 running → 409，并带回已有 job_id 便于前端重连
        raise HTTPException(
            status_code=409,
            detail={"message": "该方案已有进行中的任务", "job_id": exc.job_id},
        ) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="方案不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    schedule_job(job_id, request.artifact)  # 非阻塞：立刻返回 job_id
    return CreateJobResponse(job_id=job_id)


@router.get("/{job_id}", response_model=JobDetailResponse)
async def api_get_job(job_id: str, user=Depends(get_current_user)):
    """轮询兜底：不走 SSE 时也可查状态。"""
    try:
        job = get_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    _assert_job_owner(job, user)
    return _job_to_response(job)


@router.post("/{job_id}/cancel", response_model=JobDetailResponse)
async def api_cancel_job(job_id: str, user=Depends(get_current_user)):
    """显式取消（≠ 断线）。保留已落库草稿。"""
    try:
        job = get_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    _assert_job_owner(job, user)
    updated = request_cancel(job_id)
    return _job_to_response(updated)


@router.get("/{job_id}/stream")
async def api_stream_job(job_id: str, user=Depends(get_current_user)):
    """SSE 兼容：先 snapshot；若已结束则补 done/error；否则订阅 job_bus。"""
    try:
        job = get_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    _assert_job_owner(job, user)

    async def generate():
        current = get_job(job_id)
        yield _sse_line(_build_snapshot_event(current))

        # 已完成：直接回放 result，不必再订阅
        if current["status"] == "completed":
            if current.get("result_json"):
                try:
                    yield _sse_line(json.loads(current["result_json"]))
                except json.JSONDecodeError:
                    yield _sse_line({"type": "done", "content": current.get("draft_content") or ""})
            else:
                yield _sse_line({"type": "done", "content": current.get("draft_content") or ""})
            yield "data: [DONE]\n\n"
            return

        # 已失败：推 error 后结束
        if current["status"] == "failed":
            yield _sse_line(
                {
                    "type": "error",
                    "message": current.get("error") or "生成失败",
                }
            )
            yield "data: [DONE]\n\n"
            return

        # 进行中：订阅总线，最长空等 300s 后复查 DB 状态
        queue = subscribe(job_id)
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=300.0)
                except asyncio.TimeoutError:
                    refreshed = get_job(job_id)
                    if refreshed["status"] in ("completed", "failed", "cancelled"):
                        break
                    continue  # 仍在跑：继续等

                yield _sse_line(event)
                if event.get("type") == "error":
                    break
                if event.get("type") == "run_summary":
                    break  # 与 conversation SSE 约定：summary 后收尾

            final = get_job(job_id)
            if final["status"] == "completed" and final.get("result_json"):
                # done / run_summary 可能已由 runner 推送，此处无需重复
                pass
        finally:
            unsubscribe(job_id, queue)  # 防泄漏

        yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)
