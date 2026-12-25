"""
澄清对话结构化响应解析。

LLM 在自然语言回复末尾附加：

```clarification_state
{"open_questions": [...], "ready_to_generate": true/false}
```

本模块负责：
1. 从完整回复中剥离展示文本与 meta
2. 流式过程中隐藏尚未闭合的 fence，避免用户看到 JSON 碎片
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

# fence 语言标记名，与前端 strip 逻辑、系统提示词约定一致
CLARIFICATION_STATE_FENCE = "clarification_state"

# 匹配完整 ```clarification_state ... ``` 块
_FENCE_BLOCK_PATTERN = re.compile(
    rf"```(?:{CLARIFICATION_STATE_FENCE})\s*\n(.*?)\n```",
    re.DOTALL | re.IGNORECASE,
)

# 匹配行末可能刚开始的 ``` 或 ```clarification_state（流式半截）
_FENCE_START_PATTERN = re.compile(
    rf"\n?```(?:{CLARIFICATION_STATE_FENCE})?\s*$",
    re.IGNORECASE,
)


def normalize_clarification_meta(data: Dict[str, Any]) -> Dict[str, Any]:
    """清洗模型 JSON：最多 5 条问题；有未决问题时强制 ready=false。"""
    raw_questions = data.get("open_questions", [])
    open_questions: List[str] = []
    if isinstance(raw_questions, list):
        open_questions = [
            str(item).strip()
            for item in raw_questions
            if str(item).strip()
        ][:5]  # 防止模型一次抛出过多问题

    ready_to_generate = bool(data.get("ready_to_generate", False))
    if open_questions:
        ready_to_generate = False  # 与提示词规则对齐：有问题则不可生成

    return {
        "open_questions": open_questions,
        "ready_to_generate": ready_to_generate,
    }


def _parse_meta_json(json_text: str) -> Optional[Dict[str, Any]]:
    """解析 fence 内 JSON；失败返回 None（调用方只展示纯文本）。"""
    text = json_text.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return normalize_clarification_meta(parsed)


def parse_clarification_response(raw_text: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """从完整 AI 回复中分离展示文本与 clarification_meta。"""
    match = _FENCE_BLOCK_PATTERN.search(raw_text)
    if not match:
        return raw_text, None  # 无结构化块：整段当展示文本

    display_content = raw_text[: match.start()].rstrip()  # fence 之前给人看
    meta = _parse_meta_json(match.group(1))
    return display_content, meta


def strip_clarification_state_block(text: str) -> str:
    """流式展示用：移除已出现或部分出现的 clarification_state 代码块。"""
    if not text:
        return text

    # 已闭合的完整块：直接截到块前
    complete = _FENCE_BLOCK_PATTERN.search(text)
    if complete:
        return text[: complete.start()].rstrip()

    # 已出现完整 marker 但尚未闭合
    marker = f"```{CLARIFICATION_STATE_FENCE}"
    marker_idx = text.find(marker)
    if marker_idx >= 0:
        return text[:marker_idx].rstrip()

    # 流式末尾可能是 marker 的前缀（如 ```clar），逐长度剥离
    for length in range(len(marker) - 1, 2, -1):
        partial = marker[:length]
        if text.endswith(partial):
            return text[: -len(partial)].rstrip()

    # 行末单独的 ```
    partial_fence = _FENCE_START_PATTERN.search(text)
    if partial_fence and partial_fence.start() is not None:
        return text[: partial_fence.start()].rstrip()

    return text
