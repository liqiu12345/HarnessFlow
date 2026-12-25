"""
PRD Writer Agent：只负责「写」和「按评审改写」，不负责评审。

由 DocumentService 在 writer_started / rewrite_started 阶段调用；
通过 astream 产出 text_delta，供 JobRunner 推给前端 SSE。
"""

from typing import Any, AsyncGenerator, Dict, List

from langchain_core.messages import HumanMessage, SystemMessage

from services.conversation_service import _build_lc_messages  # dict 消息 → LangChain 消息
from services.llm_factory import get_tracked_llm  # 带 metrics 埋点的 Chat 模型
from services.llm_metrics import LlmStep  # 步骤枚举，用于日志区分 writer/rewrite
from services.prompts import (
    PRD_GENERATION_PROMPT,  # 首次起草的用户侧指令
    PRD_REWRITE_PROMPT_TEMPLATE,  # 带草稿+评审的改写模板
    PRD_WRITER_SYSTEM_PROMPT,  # 写作者人设
)


class PrdWriterAgent:
    """独立的 PRD writer agent，专注于文档写作。"""

    async def write_stream(
        self,
        conversation_messages: List[Dict[str, str]],
    ) -> AsyncGenerator[Dict[str, str], None]:
        """首次起草：系统人设 + 历史对话 + 生成指令，流式输出正文片段。"""
        llm = get_tracked_llm(LlmStep.PRD_WRITER.value, temperature=0.3)
        lc_messages = [SystemMessage(content=PRD_WRITER_SYSTEM_PROMPT)]
        lc_messages.extend(_build_lc_messages(conversation_messages))
        lc_messages.append(HumanMessage(content=PRD_GENERATION_PROMPT))

        async for chunk in llm.astream(lc_messages):
            if chunk.content:
                # phase=writer 便于前端 GenerationStepper 高亮「撰写中」
                yield {"type": "text_delta", "phase": "writer", "content": chunk.content}

    async def rewrite_stream(
        self,
        conversation_messages: List[Dict[str, str]],
        current_draft: str,
        review_result: Dict[str, Any],
    ) -> AsyncGenerator[Dict[str, str], None]:
        """评审未通过时改写：把当前草稿与 review JSON 填进改写模板。"""
        llm = get_tracked_llm(LlmStep.PRD_REWRITE.value, temperature=0.2)
        lc_messages = [SystemMessage(content=PRD_WRITER_SYSTEM_PROMPT)]
        lc_messages.extend(_build_lc_messages(conversation_messages))
        lc_messages.append(
            HumanMessage(
                content=PRD_REWRITE_PROMPT_TEMPLATE.format(
                    current_draft=current_draft,
                    review_result=review_result,
                )
            )
        )

        async for chunk in llm.astream(lc_messages):
            if chunk.content:
                yield {"type": "text_delta", "phase": "rewrite", "content": chunk.content}
