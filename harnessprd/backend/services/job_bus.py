"""
同进程 Job 事件总线。

把 JobRunner（生产者）与 /api/jobs/{id}/stream SSE（消费者）解耦：
- subscribe：前端打开 SSE 时注册一个 asyncio.Queue
- publish：runner 每推进一步把 event 放进该 job 的所有队列
- unsubscribe：SSE 结束时摘掉队列，避免泄漏

注意：仅单进程有效；多 worker 需换 Redis 等外部总线。
"""

import asyncio
from typing import Dict, List

# job_id -> 该任务的所有订阅队列（一个浏览器标签页通常一条）
_subscribers: Dict[str, List[asyncio.Queue]] = {}


def subscribe(job_id: str) -> asyncio.Queue:
    """为指定 Job 注册订阅者，返回供 SSE 协程 await 的队列。"""
    queue: asyncio.Queue = asyncio.Queue()
    _subscribers.setdefault(job_id, []).append(queue)
    return queue


def unsubscribe(job_id: str, queue: asyncio.Queue) -> None:
    """SSE 断开或生成器结束时移除队列；若该 job 无订阅者则删掉 key。"""
    queues = _subscribers.get(job_id)
    if not queues:
        return
    try:
        queues.remove(queue)
    except ValueError:
        # 重复 unsubscribe 时忽略
        return
    if not queues:
        _subscribers.pop(job_id, None)


async def publish(job_id: str, event: dict) -> None:
    """向该 Job 当前所有订阅者广播同一事件（如 phase / text_delta / done）。"""
    # list(...) 拷贝，避免迭代时 unsubscribe 改动原列表
    for queue in list(_subscribers.get(job_id, [])):
        await queue.put(event)
