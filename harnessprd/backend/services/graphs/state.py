"""LangGraph 多 Agent 共享状态定义。"""

from __future__ import annotations  # 允许前向引用类型注解

from typing import Annotated, Any, Dict, List, Optional, TypedDict  # 状态字段类型

from langgraph.graph.message import add_messages  # messages 用归约函数追加，而非整表覆盖


class GraphState(TypedDict, total=False):
    """
    协作图状态。
    total=False：字段均可选，便于节点只返回局部更新。
    messages 是真正的 Agent 对话总线，不是流水线旁路字段。
    """

    # 对话总线：Annotated + add_messages → 多次返回的消息会追加合并
    messages: Annotated[list, add_messages]
    # 结构化需求摘要（事实来源）
    requirements_summary: Dict[str, Any]
    # 澄清对话拼成的补充上下文
    conversation_context: str
    # 产物类型，PRD 图固定为 prd
    artifact: str
    # 当前 PRD 草稿正文
    draft: str
    # Critic 审查结果 JSON（passed/summary/issues）
    review: Optional[Dict[str, Any]]
    # 检索引用列表（供防幻觉粗检）
    citations: List[Dict[str, Any]]
    # Supervisor 路由目标：researcher | writer | critic | FINISH
    next_speaker: str
    # 已进行的协作轮次
    turn: int
    # 轮次上限，防止智能体互相踢皮球
    max_turns: int
    # V3：剩余可调度预算（与 max_turns 对齐，耗尽强制收束）
    turn_budget: int
    # V3：当前 Worker 角色（白名单 / bind_tools 用）
    worker_role: str
    # V3：轻量 A2A 信封列表
    a2a_inbox: List[Dict[str, Any]]
    # V3：协作追踪 id（写进信封）
    trace_id: str
    # JWT 对应用户，工具侧做隔离
    user_id: str
    # 当前方案 ID，记忆可按 session 过滤
    session_id: str
    # 长任务 ID；无人审 job 时 HITL 可跳过
    job_id: str
    # 降级信息汇总（milvus/redis/llm/hitl…）
    degradation: Dict[str, Any]
    # 真实 tool_calls 轨迹，供 WS / 导出观测
    tool_trace: List[Dict[str, Any]]
    # 可读对话摘要，前端展示用（可由 A2A 投影）
    agent_dialogue: List[Dict[str, Any]]
    # Supervisor 是否宣告协作结束
    done: bool
    # 图内 HITL 决策（approve / revise / cancel）
    hitl_decision: Optional[Dict[str, Any]]
    # 已做过一次人审或跳过，避免二次 interrupt 死循环
    skip_hitl: bool
    # 人审选择取消
    cancelled: bool
    # V3：Harness 断言结果（收尾写入）
    harness: Optional[Dict[str, Any]]
    # V3：失败断言是否要求再进人审
    force_hitl_review: bool
