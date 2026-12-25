"""
LLM 实例工厂。

- get_llm：按 settings 创建 Anthropic 或 OpenAI 兼容 Chat 模型
- TrackedChatModel：包装 ainvoke/astream，做 Token 预算检查与步骤埋点
- get_tracked_llm：业务侧统一入口（传入 LlmStep 名）
"""

import logging
import time
from typing import Any, AsyncIterator

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import BaseMessage
from langchain_openai import ChatOpenAI

from core.config import settings
from core.request_context import get_request_id
from services.llm_metrics import (
    RunMetricsCollector,
    build_step_metrics,
    log_llm_step,
)
from services.model_registry import resolve_max_output
from services.token_estimator import (
    BudgetExceededError,
    check_budget,
    estimate_tokens,
    log_token_budget_warn,
)

logger = logging.getLogger(__name__)


def get_llm(temperature: float = 0.7):
    """根据环境配置创建原始 LLM 实例（无埋点）。"""
    if (settings.llm_provider_mode or "real").lower() == "mock":
        from services.mock_llm import MockChatModel

        run = RunMetricsCollector.current()
        if run is not None:
            # 通过 collector 写 degradation（若当前在 run 内）
            try:
                from services.llm_metrics import RunMetricsCollector as RMC

                coll = RMC(run)
                coll.set_degradation({"llm": "mock"})
            except Exception:
                if run.degradation is None:
                    run.degradation = {}
                run.degradation["llm"] = "mock"
        return MockChatModel(temperature=temperature)

    model = settings.default_llm_model or "gpt-4o"
    max_tokens = resolve_max_output(model)  # 查 models.yaml 物理上限
    if settings.default_llm_provider == "anthropic":
        kwargs = dict(
            anthropic_api_key=settings.anthropic_credential,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if settings.anthropic_base_url:
            kwargs["base_url"] = settings.anthropic_base_url  # 兼容网关
        if settings.anthropic_auth_token:
            # 部分网关要求 Authorization Bearer，而不是 x-api-key
            kwargs["default_headers"] = {
                "Authorization": f"Bearer {settings.anthropic_auth_token}",
            }
        return ChatAnthropic(**kwargs)
    # openai / DeepSeek 等兼容协议
    kwargs = dict(
        openai_api_key=settings.openai_api_key,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    base_url = (settings.openai_base_url or "").strip()
    # DeepSeek：未显式配 BASE_URL 时自动指向官方兼容端点
    if not base_url and model.lower().startswith("deepseek"):
        base_url = "https://api.deepseek.com/v1"
    if base_url:
        kwargs["base_url"] = base_url
    return ChatOpenAI(**kwargs)


class TrackedChatModel:
    """包装 LLM，记录 step 耗时与 token 用量，并在调用前做预算检查。"""

    def __init__(self, llm: Any, step: str):
        self._llm = llm
        self._step = step  # 如 prd_writer，写入 run_summary.steps
        if (settings.llm_provider_mode or "real").lower() == "mock":
            self._model_name = "mock-llm"
        else:
            self._model_name = settings.default_llm_model or "unknown"

    def _run_budget_check(self, messages: list[BaseMessage]) -> None:
        """估算输入 Token；超限且 mode 不允许则抛 BudgetExceededError。"""
        token_estimate = estimate_tokens(messages, step=self._step, model=self._model_name)
        budget_check = check_budget(token_estimate, step=self._step, model=self._model_name)
        log_token_budget_warn(budget_check)
        run = RunMetricsCollector.current()
        if run is not None:
            run.set_budget(budget_check)  # 写入本次 run 的 budget 字段
        if not budget_check.allowed:
            raise BudgetExceededError(budget_check)

    def _record_step(
        self,
        usage: Any,
        duration_ms: int,
        status: str,
        error: str = "",
    ) -> None:
        """把单步结果并入当前 RunMetrics，并打结构化日志。"""
        record = build_step_metrics(
            self._step,
            self._model_name,
            usage,
            duration_ms,
            status,
            error,
        )
        run = RunMetricsCollector.current()
        if run is not None:
            run.add_step(record)
        log_llm_step({**record.to_dict(), "request_id": get_request_id()})

    async def ainvoke(self, messages: list[BaseMessage], **kwargs: Any) -> Any:
        """一次性调用（评审等非流式场景）。"""
        self._run_budget_check(messages)
        started = time.perf_counter()
        try:
            response = await self._llm.ainvoke(messages, **kwargs)
            duration_ms = int((time.perf_counter() - started) * 1000)
            usage = getattr(response, "usage_metadata", None)
            self._record_step(usage, duration_ms, "ok")
            return response
        except BudgetExceededError:
            raise  # 预算错误不再包一层 error step 语义由上层 SSE 处理
        except Exception as e:
            duration_ms = int((time.perf_counter() - started) * 1000)
            self._record_step({}, duration_ms, "error", str(e)[:200])
            raise

    async def astream(
        self,
        messages: list[BaseMessage],
        **kwargs: Any,
    ) -> AsyncIterator[Any]:
        """流式调用；usage 尽量从最后一个 chunk 读取。"""
        self._run_budget_check(messages)
        started = time.perf_counter()
        last_chunk = None
        try:
            async for chunk in self._llm.astream(messages, **kwargs):
                last_chunk = chunk
                yield chunk
            duration_ms = int((time.perf_counter() - started) * 1000)
            usage = getattr(last_chunk, "usage_metadata", None) if last_chunk else None
            if not usage:
                logger.debug(
                    "stream response missing usage_metadata for step=%s model=%s",
                    self._step,
                    self._model_name,
                )
            self._record_step(usage, duration_ms, "ok")
        except BudgetExceededError:
            raise
        except Exception as e:
            duration_ms = int((time.perf_counter() - started) * 1000)
            self._record_step({}, duration_ms, "error", str(e)[:200])
            raise


def get_tracked_llm(step: str, temperature: float = 0.7) -> TrackedChatModel:
    """返回带观测的 LLM 包装实例（业务代码应优先用这个）。"""
    return TrackedChatModel(get_llm(temperature=temperature), step=step)
