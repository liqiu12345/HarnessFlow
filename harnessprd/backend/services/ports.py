"""
编排与传输解耦端口（完整版核心）。

Graph / JobRunner 只依赖 JobEventPort / HumanGatePort；
WebSocket、SSE、单元测试 Fake 都是适配器，禁止 Graph 直接 import websocket。
"""

from __future__ import annotations  # 推迟求值注解

import asyncio  # Queue / Future / wait_for
from typing import Any, Dict, Optional, Protocol, runtime_checkable  # 协议与运行时检查


@runtime_checkable
class JobEventPort(Protocol):
    """向订阅者广播 Job 进度事件（snapshot/chunk/phase/review/done/error/hitl_request/...）。"""

    async def publish(self, job_id: str, event: Dict[str, Any]) -> None: ...  # 广播一条

    def subscribe(self, job_id: str) -> asyncio.Queue: ...  # 注册订阅队列

    def unsubscribe(self, job_id: str, queue: asyncio.Queue) -> None: ...  # 摘掉队列防泄漏


@runtime_checkable
class HumanGatePort(Protocol):
    """人在环硬等待：用 Future，禁止 time.sleep / 同步阻塞事件循环。"""

    async def request_decision(
        self,
        job_id: str,
        request: Dict[str, Any],
        *,
        timeout: float,
    ) -> Dict[str, Any]: ...  # 等待决策或超时

    def submit_decision(self, job_id: str, decision: Dict[str, Any]) -> bool: ...  # WS 侧提交

    def cancel_wait(self, job_id: str) -> None: ...  # 取消等待（任务取消时）


class InProcessJobEventPort:
    """基于进程内 asyncio.Queue 的默认实现（包装 job_bus）。"""

    def __init__(self):
        from services import job_bus  # 延迟导入，避免循环依赖

        self._bus = job_bus  # 真正的 pub/sub 实现

    async def publish(self, job_id: str, event: Dict[str, Any]) -> None:
        await self._bus.publish(job_id, event)  # 转发给所有订阅该 job 的队列

    def subscribe(self, job_id: str) -> asyncio.Queue:
        return self._bus.subscribe(job_id)  # 新建 Queue 并登记

    def unsubscribe(self, job_id: str, queue: asyncio.Queue) -> None:
        self._bus.unsubscribe(job_id, queue)  # SSE/WS 结束时调用


class InProcessHumanGatePort:
    """进程内 HITL：每个 job 一个 Future；WS 提交决策时 set_result。"""

    def __init__(self):
        self._pending: Dict[str, asyncio.Future] = {}  # job_id → 等待中的 Future
        self._lock = asyncio.Lock()  # 保护 _pending 并发读写

    async def request_decision(
        self,
        job_id: str,
        request: Dict[str, Any],
        *,
        timeout: float,
    ) -> Dict[str, Any]:
        loop = asyncio.get_running_loop()  # 当前事件循环
        fut: asyncio.Future = loop.create_future()  # 待 set_result 的 Future
        async with self._lock:  # 串行化替换旧等待
            old = self._pending.pop(job_id, None)  # 若已有未完成等待
            if old and not old.done():
                old.cancel()  # 取消旧 Future，避免泄漏
            self._pending[job_id] = fut  # 登记新等待

        try:
            # shield：超时后仍允许晚到的 decision 被消化；外层 wait_for 控超时
            return await asyncio.wait_for(asyncio.shield(fut), timeout=timeout)
        except asyncio.TimeoutError:
            # 超时视为可继续：上层把 timeout 当成 approve
            return {"action": "timeout", "request": request}
        finally:
            async with self._lock:
                # 只有仍是自己登记的 Future 才弹出
                if self._pending.get(job_id) is fut:
                    self._pending.pop(job_id, None)

    def submit_decision(self, job_id: str, decision: Dict[str, Any]) -> bool:
        fut = self._pending.get(job_id)  # 查找等待者
        if fut is None or fut.done():
            return False  # 没有人在等 / 已结束
        fut.set_result(decision)  # 唤醒 request_decision
        return True

    def cancel_wait(self, job_id: str) -> None:
        fut = self._pending.pop(job_id, None)  # 取出并删除
        if fut and not fut.done():
            fut.set_result({"action": "cancel"})  # 以 cancel 决策结束等待


class FakeJobEventPort:
    """测试用：记录事件并可选回放给订阅者。"""

    def __init__(self):
        self.events: list[tuple[str, Dict[str, Any]]] = []  # 全量事件日志
        self._subs: Dict[str, list[asyncio.Queue]] = {}  # job_id → queues

    async def publish(self, job_id: str, event: Dict[str, Any]) -> None:
        self.events.append((job_id, event))  # 先记日志
        for q in list(self._subs.get(job_id, [])):  # 拷贝列表防迭代修改
            await q.put(event)  # 推给每个订阅者

    def subscribe(self, job_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()  # 新队列
        self._subs.setdefault(job_id, []).append(q)  # 登记
        return q

    def unsubscribe(self, job_id: str, queue: asyncio.Queue) -> None:
        qs = self._subs.get(job_id) or []  # 当前订阅列表
        if queue in qs:
            qs.remove(queue)  # 移除
        if not qs:
            self._subs.pop(job_id, None)  # 空则删 key


class FakeHumanGatePort:
    """测试用：可预设决策序列。"""

    def __init__(self, decisions: Optional[list[Dict[str, Any]]] = None):
        self._decisions = list(decisions or [{"action": "approve"}])  # 默认通过
        self.requests: list[Dict[str, Any]] = []  # 记录收到的请求

    async def request_decision(
        self,
        job_id: str,
        request: Dict[str, Any],
        *,
        timeout: float,
    ) -> Dict[str, Any]:
        self.requests.append({"job_id": job_id, "request": request})  # 便于断言
        if self._decisions:
            return self._decisions.pop(0)  # 弹出下一个预设
        return {"action": "approve"}  # 空了就通过

    def submit_decision(self, job_id: str, decision: Dict[str, Any]) -> bool:
        self._decisions.append(decision)  # 追加到队列尾
        return True

    def cancel_wait(self, job_id: str) -> None:
        self._decisions.insert(0, {"action": "cancel"})  # 插到队首立即生效


# 进程级默认端口（测试可 set_* 替换）
job_events: JobEventPort = InProcessJobEventPort()
human_gate: HumanGatePort = InProcessHumanGatePort()


def set_job_events(port: JobEventPort) -> None:
    global job_events  # 替换全局事件端口
    job_events = port


def set_human_gate(port: HumanGatePort) -> None:
    global human_gate  # 替换全局 HITL 端口
    human_gate = port
