"""
Redis 会话/任务快照增强（完整版默认开启）。

权威数据仍在 SQLite；Redis 只做加速缓存。
连不上 / ping 失败 → 静默降级（degraded=true），主流程继续。
"""

from __future__ import annotations  # 允许前向引用类型注解

import json  # 快照序列化
import logging  # 降级时打 warning，不抛给调用方
from typing import Any, Dict, Optional  # 类型提示

from core.config import settings  # 读取 redis_enabled / redis_url

logger = logging.getLogger(__name__)  # 本模块日志器

_client = None  # 懒加载的 Redis 客户端单例
_client_failed = False  # 一旦失败置 True，避免每次请求都重试连爆


def _get_client():
    """
    获取 Redis 客户端。

    - redis_enabled=False → 直接 None（极少用；完整版默认 True）
    - 连接/ping 失败 → _client_failed，后续一律跳过
    """
    global _client, _client_failed  # 修改模块级缓存
    # 未开启：跳过（完整版默认 True，一般不会进这里）
    if not settings.redis_enabled:
        return None
    # 已经判定挂了：不再尝试
    if _client_failed:
        return None
    # 已有健康客户端：复用
    if _client is not None:
        return _client
    # 解析 URL：空字符串时回落到本机默认
    url = (settings.redis_url or "").strip() or "redis://localhost:6379/0"
    try:
        import redis  # type: ignore  # 依赖在 requirements；缺包也算降级

        _client = redis.Redis.from_url(url, decode_responses=True)  # 字符串编解码
        _client.ping()  # 探活；失败进 except
        return _client
    except Exception as exc:
        # 任何异常都降级：不抛给 JobRunner
        logger.warning("Redis unavailable, degrade skip: %s", exc)
        _client_failed = True
        _client = None
        return None


def redis_status() -> Dict[str, Any]:
    """供 run_summary / 配置树展示：是否开启、是否可用、是否已降级。"""
    client = _get_client()  # 可能触发一次连接尝试
    return {
        "enabled": bool(settings.redis_enabled),  # 配置意图
        "available": client is not None,  # 此刻能否用
        "degraded": _client_failed or (settings.redis_enabled and client is None),
        "url_configured": bool((settings.redis_url or "").strip()),
    }


def save_job_snapshot(job_id: str, payload: Dict[str, Any], ttl_sec: int = 3600) -> bool:
    """写入 Job 草稿快照；失败返回 False，调用方忽略即可。"""
    client = _get_client()  # 可能为 None
    if not client:
        return False  # 降级：当作没写
    try:
        # key 带命名空间，避免与其它应用冲突
        client.setex(
            f"harnessprd:job:{job_id}",
            ttl_sec,
            json.dumps(payload, ensure_ascii=False),
        )
        return True
    except Exception as exc:
        logger.warning("Redis save_job_snapshot failed: %s", exc)
        return False


def load_job_snapshot(job_id: str) -> Optional[Dict[str, Any]]:
    """读取 Job 快照；没有或失败返回 None。"""
    client = _get_client()
    if not client:
        return None
    try:
        raw = client.get(f"harnessprd:job:{job_id}")  # 可能为 None
        if not raw:
            return None
        return json.loads(raw)  # 反序列化字典
    except Exception as exc:
        logger.warning("Redis load_job_snapshot failed: %s", exc)
        return None


def save_session_snapshot(session_id: str, payload: Dict[str, Any], ttl_sec: int = 86400) -> bool:
    """写入方案快照；失败返回 False。"""
    client = _get_client()
    if not client:
        return False
    try:
        client.setex(
            f"harnessprd:session:{session_id}",
            ttl_sec,
            json.dumps(payload, ensure_ascii=False),
        )
        return True
    except Exception as exc:
        logger.warning("Redis save_session_snapshot failed: %s", exc)
        return False
