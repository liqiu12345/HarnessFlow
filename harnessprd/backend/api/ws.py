"""
V2 主路径 WebSocket：Job 进度 + HITL 决策 + 取消（完整版）。

协议：
- 连接：WS /api/ws/jobs/{job_id}?token=<jwt>
- 服务端 → 客户端：与 SSE 同构的 JSON 事件（先 snapshot，再增量）
- 客户端 → 服务端：
  {"type":"cancel"}
  {"type":"hitl_decision","action":"approve"|"revise"|"cancel","feedback":"..."}
  {"type":"ping"}

断线默认不取消任务；取消必须显式发 cancel 或 POST /api/jobs/{id}/cancel。
"""

from __future__ import annotations  # 推迟注解

import asyncio  # 并发泵事件 / 等 stop
import json  # 解析 result_json
import logging  # 断线与异常日志
from typing import Any, Dict, Optional  # 类型

from fastapi import APIRouter, WebSocket, WebSocketDisconnect  # WS 路由

from services.auth_service import AuthError, decode_access_token, get_user_by_id  # JWT
from services.job_service import get_job, request_cancel  # Job 读写 / 取消标记
from services.ports import human_gate, job_events  # 与编排解耦的端口
from services.session_service import get_session_owner_id  # 归属校验

router = APIRouter(tags=["websocket"])  # 无 prefix，路径写全
logger = logging.getLogger(__name__)


def _build_snapshot_event(job: Dict[str, Any]) -> Dict[str, Any]:
    """首包：让晚订阅客户端立刻对齐草稿与阶段。"""
    return {
        "type": "snapshot",
        "status": job["status"],
        "phase": job["phase"],
        "artifact": job["artifact"],
        "draft_content": job.get("draft_content") or "",
        "review": job.get("review"),
    }


async def _authenticate_ws(websocket: WebSocket, token: Optional[str]) -> Dict[str, Any]:
    """用 query token 鉴权；失败关连接并抛 AuthError。"""
    if not token:
        await websocket.close(code=4401, reason="未登录")
        raise AuthError("未登录")
    payload = decode_access_token(token)  # 校验签名与过期
    user = get_user_by_id(payload.get("sub") or "")  # sub = user_id
    if not user:
        await websocket.close(code=4401, reason="用户不存在")
        raise AuthError("用户不存在")
    return user


def _assert_job_access(job: Dict[str, Any], user: Dict[str, Any]) -> None:
    """按 session.user_id 强隔离。"""
    owner = get_session_owner_id(job["session_id"])
    if owner != user["id"]:
        raise PermissionError("无权访问该任务")


@router.websocket("/api/ws/jobs/{job_id}")
async def ws_job_events(websocket: WebSocket, job_id: str):
    """单个 Job 的进度通道：先 snapshot，再增量；可收 cancel / hitl_decision。"""
    token = websocket.query_params.get("token")  # 浏览器 WS 用 query 带 JWT
    await websocket.accept()  # 先 accept 再鉴权，便于回错误 JSON

    try:
        user = await _authenticate_ws(websocket, token)  # JWT → user
        job = get_job(job_id)  # 不存在 → KeyError
        _assert_job_access(job, user)  # 归属
    except KeyError:
        await websocket.send_json({"type": "error", "message": "任务不存在"})
        await websocket.close(code=4404)
        return
    except (AuthError, PermissionError) as exc:
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=4403)
        return

    # ---------- 首包快照 ----------
    current = get_job(job_id)
    await websocket.send_json(_build_snapshot_event(current))

    # 已完成：回放 result 后结束（支持刷新重连看终态）
    if current["status"] == "completed":
        if current.get("result_json"):
            try:
                await websocket.send_json(json.loads(current["result_json"]))
            except json.JSONDecodeError:
                await websocket.send_json(
                    {"type": "done", "content": current.get("draft_content") or ""}
                )
        else:
            await websocket.send_json(
                {"type": "done", "content": current.get("draft_content") or ""}
            )
        await websocket.send_json({"type": "stream_end"})
        await websocket.close()
        return

    # 已失败/取消：推终态后结束
    if current["status"] in ("failed", "cancelled"):
        await websocket.send_json(
            {
                "type": "error" if current["status"] == "failed" else "cancelled",
                "message": current.get("error") or current["status"],
                "draft_content": current.get("draft_content") or "",
            }
        )
        await websocket.send_json({"type": "stream_end"})
        await websocket.close()
        return

    # ---------- 进行中：订阅事件总线 + 收客户端指令 ----------
    queue = job_events.subscribe(job_id)  # 注册 asyncio.Queue
    stop = asyncio.Event()  # 任一泵结束则通知对方

    async def pump_events():
        """服务端 → 客户端：转发 JobRunner 事件。"""
        try:
            while not stop.is_set():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30.0)
                except asyncio.TimeoutError:
                    # 空闲探活：顺便看 Job 是否已结束
                    refreshed = get_job(job_id)
                    if refreshed["status"] in ("completed", "failed", "cancelled"):
                        break
                    await websocket.send_json({"type": "ping"})
                    continue
                await websocket.send_json(event)  # 原样推 JSON
                if event.get("type") in ("error", "run_summary", "cancelled"):
                    break  # 终态类事件后收尾
        except Exception:
            logger.exception("WS pump failed for job %s", job_id)
        finally:
            stop.set()

    async def pump_client():
        """客户端 → 服务端：cancel / hitl_decision / ping。"""
        try:
            while not stop.is_set():
                raw = await websocket.receive_text()  # 阻塞等文本帧
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue  # 非法 JSON 忽略
                mtype = msg.get("type")
                if mtype == "ping":
                    await websocket.send_json({"type": "pong"})
                elif mtype == "cancel":
                    request_cancel(job_id)  # 只打标；Runner 轮询到即停
                    await websocket.send_json(
                        {"type": "cancel_acked", "message": "已请求取消"}
                    )
                elif mtype == "hitl_decision":
                    decision = {
                        "action": msg.get("action") or "approve",
                        "feedback": msg.get("feedback") or "",
                    }
                    ok = human_gate.submit_decision(job_id, decision)  # 唤醒 Graph
                    await websocket.send_json(
                        {
                            "type": "hitl_acked",
                            "accepted": ok,
                            "decision": decision,
                        }
                    )
        except WebSocketDisconnect:
            # 断线 ≠ 取消：后台 Job 继续跑，草稿仍在
            logger.info("WS disconnected for job %s (task continues)", job_id)
        except Exception:
            logger.exception("WS client pump failed for job %s", job_id)
        finally:
            stop.set()

    event_task = asyncio.create_task(pump_events())  # 上行泵
    client_task = asyncio.create_task(pump_client())  # 下行泵
    try:
        await stop.wait()  # 等到任一侧结束
    finally:
        stop.set()
        job_events.unsubscribe(job_id, queue)  # 防泄漏
        event_task.cancel()
        client_task.cancel()
        try:
            await websocket.send_json({"type": "stream_end"})
        except Exception:
            pass  # 连接可能已断
        try:
            await websocket.close()
        except Exception:
            pass
