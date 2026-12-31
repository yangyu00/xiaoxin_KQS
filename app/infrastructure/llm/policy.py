"""LLM 调用策略的唯一执行器。

把「传输层重试 / 退避 / 整体超时」与「ChatOpenAI 构造参数」收在一处，
供两条编排链路共用同一份 ``CallPolicy.run``：

- ``LLMService._call_with_retry``（INT / ANS / EXEC 的 ``invoke_*`` 链路）；
- ``GovernanceMiddleware.awrap_model_call``（``create_agent`` 的模型调用）。

Agent 侧由装配层把 ``LLMCallConfig.agent_max_retries`` 覆盖为 ``max_retries``
后构造同名策略对象，因此两条链路的退避、超时与异常分类完全同源；
ChatOpenAI 的 SDK 层重试一律关闭，不会与 ``run()`` 叠加放大。
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from app.core import deadline as request_deadline
from app.core.llm_call_config import LLMCallConfig
from app.infrastructure.llm.errors import is_retryable

T = TypeVar("T")

OnFailure = Callable[..., None]
OnRetry = Callable[..., None]


def build_chat_kwargs(
    *,
    base_url: str,
    model: str,
    api_key: str,
    temperature: float,
    config: LLMCallConfig,
) -> dict[str, Any]:
    """构造 ChatOpenAI 入参；两条链路唯一的参数来源。"""
    kwargs: dict[str, Any] = {
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "temperature": temperature,
        "timeout": config.timeout,
        # 重试统一由 CallPolicy.run 执行（invoke_* 与 awrap_model_call 两条链路），
        # SDK 层恒关，避免「SDK 重试 × CallPolicy 重试」叠加上游压力。
        "max_retries": 0,
        "model_kwargs": {"stream_options": {"include_usage": True}},
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }
    if config.max_tokens is not None:
        kwargs["max_tokens"] = config.max_tokens
    return kwargs


class CallPolicy:
    """一份策略对象，两处执行入口。"""

    def __init__(self, config: LLMCallConfig | None = None) -> None:
        self.cfg = config or LLMCallConfig()

    @property
    def sdk_max_retries(self) -> int:
        """只读口径；不向 ChatOpenAI 下发。

        Agent 侧重试次数由装配层 ``replace(cfg, max_retries=agent_max_retries)``
        构造的 ``CallPolicy.run`` 执行；默认配置为 0。
        """
        return max(0, int(self.cfg.agent_max_retries))

    @property
    def allow_agent_fallback_on_first_error(self) -> bool:
        """首事件前失败时是否允许切备用端点；默认关闭。"""
        return bool(self.cfg.agent_fallback_on_first_error)

    def backoff(self, attempt: int) -> float:
        base = min(
            self.cfg.retry_backoff_base * (2 ** (attempt - 1)),
            self.cfg.retry_backoff_max,
        )
        return base + random.uniform(0.0, self.cfg.retry_jitter)

    def should_retry(self, attempt: int, exc: BaseException, *, emitted: bool = False) -> bool:
        """唯一的传输层重试判据；``emitted`` 供流式链路禁止重放已推送内容。

        ``LLMService._stream_chunks`` 与非流式 ``run`` 共用本方法，避免两套
        attempt 上限 / 异常分类口径各自漂移。
        """
        return (
            not emitted
            and attempt <= self.cfg.max_retries
            and is_retryable(exc)
        )

    async def run(
        self,
        make_coro: Callable[[], Awaitable[T]],
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
        on_failure: OnFailure,
        on_retry: OnRetry,
    ) -> tuple[T, int]:
        """每次重试都通过工厂重新创建协程；不可重试异常直接上抛。"""
        started = time.perf_counter()
        attempt = 0
        while True:
            attempt += 1
            try:
                # 双保险：ChatOpenAI 的 timeout 下发到 httpx，这里再用
                # asyncio.timeout 兜住整体耗时，避免 SDK 版本差异导致超时失效。
                # 单次调用不超过请求剩余预算，避免重试 × 多节点把总耗时叠穿 /ask 上限。
                async with asyncio.timeout(request_deadline.capped(self.cfg.timeout)):
                    result = await make_coro()
                return result, attempt
            except Exception as exc:  # noqa: BLE001 - 统一做异常分类
                duration_ms = (time.perf_counter() - started) * 1000
                if not self.should_retry(attempt, exc):
                    on_failure(
                        call_type=call_type,
                        system_prompt=system_prompt,
                        user_input=user_input,
                        reason="模型调用异常",
                        exc=exc,
                        attempt=attempt,
                        duration_ms=duration_ms,
                    )
                    raise
                delay = self.backoff(attempt)
                on_retry(
                    call_type=call_type,
                    attempt=attempt,
                    exception=exc,
                    delay=delay,
                )
                await asyncio.sleep(delay)
