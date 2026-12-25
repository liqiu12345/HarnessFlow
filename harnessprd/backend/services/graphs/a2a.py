"""
轻量 A2A（Agent-to-Agent）消息信封。

定位：
- 不是 Redis/Kafka 那种独立消息中间件，而是「图状态里的 JSON 信封」
- Supervisor 发 assign，Worker 回 report/critique，HITL 用 hitl_ask/hitl_answer
- 信封会投影成 agent_dialogue，经 WebSocket 推给前端展示协作过程

与 MCP 的边界：A2A = Agent↔Agent；MCP = Agent↔外部工具。
"""

from __future__ import annotations  # 允许类型注解前向引用

import json  # payload 兜底序列化 / CoT JSON 解析
import re  # 从杂讯文本里抠出 JSON 对象
import time  # 信封时间戳
import uuid  # 消息 id / trace_id
from typing import Any, Dict, List, Optional

# 允许的信封类型；未知类型会降级成 report，避免脏数据污染前端
A2A_TYPES = frozenset(
    {"assign", "report", "critique", "hitl_ask", "hitl_answer", "cot", "route"}
)


def make_envelope(
    *,
    from_agent: str,
    to_agent: str,
    msg_type: str,
    payload: Optional[Dict[str, Any]] = None,
    trace_id: str = "",
) -> Dict[str, Any]:
    """构造一条标准 A2A 信封（图内点对点协作的最小约定）。"""
    t = (msg_type or "report").strip()
    if t not in A2A_TYPES:
        t = "report"  # 非法类型兜底，保证下游 UI / 断言可解析
    return {
        "id": uuid.uuid4().hex[:16],  # 单条消息主键（短 hex 够用）
        "trace_id": trace_id or uuid.uuid4().hex[:12],  # 整次协作追踪；同 Job 宜共用
        "from": from_agent or "system",
        "to": to_agent or "broadcast",
        "type": t,
        "payload": payload or {},  # 业务载荷：brief / reasoning / result / issues…
        "ts": time.time(),  # 秒级时间戳，便于排序展示
    }


def append_a2a(state: Dict[str, Any], envelope: Dict[str, Any]) -> List[Dict[str, Any]]:
    """不可变风格追加：拷贝旧 inbox 再 append，返回新列表写回 GraphState。"""
    prev = list(state.get("a2a_inbox") or [])
    prev.append(envelope)
    return prev


def project_dialogue_row(envelope: Dict[str, Any]) -> Dict[str, Any]:
    """
    把协议信封投影成前端可读的一行对话。
    优先展示 result/brief；有 CoT reasoning 时前置 [CoT] 摘要。
    """
    payload = envelope.get("payload") or {}
    reasoning = str(payload.get("reasoning") or "")
    # 多种字段名兼容：不同 Worker 可能写 result / brief / summary / text
    result = str(
        payload.get("result")
        or payload.get("brief")
        or payload.get("summary")
        or payload.get("text")
        or ""
    )
    if not result and payload:
        # 没有明确正文时，把整个 payload 压成短 JSON，避免前端空白
        result = json.dumps(payload, ensure_ascii=False)[:2000]
    content = result
    if reasoning:
        content = f"[CoT] {reasoning[:400]}\n{result}"
    return {
        "agent": envelope.get("from") or "agent",
        "content": (content or "")[:4000],  # 截断防 WS 包过大
        "a2a_type": envelope.get("type"),
        "a2a_id": envelope.get("id"),
        "to": envelope.get("to"),
        "reasoning": reasoning[:800] if reasoning else "",  # 前端可单独展示思维链
        "trace_id": envelope.get("trace_id") or "",
    }


def append_dialogue_from_a2a(
    state: Dict[str, Any], envelope: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """同步把信封投影进 agent_dialogue，供 runner 增量推 WS。"""
    prev = list(state.get("agent_dialogue") or [])
    prev.append(project_dialogue_row(envelope))
    return prev


def parse_cot(text: str) -> Dict[str, Any]:
    """
    解析 Worker CoT 结构化输出。

    期望 JSON：{"reasoning": "...", "result": "..."}（Critic 还可带 passed/issues）。
    解析失败：整段原文进 result，cot_ok=False → 上游标 cot_degraded，链路不崩。
    """
    raw = (text or "").strip()
    if not raw:
        return {"reasoning": "", "result": "", "cot_ok": False}

    def _from_obj(obj: Dict[str, Any]) -> Dict[str, Any]:
        """从已解析的 dict 抽出标准字段，并透传可选审查字段。"""
        out: Dict[str, Any] = {
            "reasoning": str(obj.get("reasoning") or ""),
            "result": str(obj.get("result") or obj.get("summary") or ""),
            # 只要出现 reasoning 或 result 之一，就认为结构基本合规
            "cot_ok": "reasoning" in obj or "result" in obj,
        }
        if "passed" in obj:
            out["passed"] = obj.get("passed")  # Critic 审查结论
        if "issues" in obj:
            out["issues"] = obj.get("issues")
        if "next" in obj:
            out["next"] = obj.get("next")  # 少数路由场景复用
        if "reason" in obj and not out["reasoning"]:
            out["reasoning"] = str(obj.get("reason") or "")
        return out

    # 路径 1：整段就是合法 JSON
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return _from_obj(obj)
    except Exception:
        pass
    # 路径 2：模型夹带了解释文字，用正则抠出第一个 {...}
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return _from_obj(obj)
        except Exception:
            pass
    # 路径 3：降级——不当失败抛异常，交给上层标 degradation
    return {"reasoning": "", "result": raw, "cot_ok": False}
