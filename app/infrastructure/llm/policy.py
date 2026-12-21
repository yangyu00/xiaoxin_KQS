"""LLM 调用策略的唯一执行器。

把「传输层重试 / 退避 / 整体超时」与「ChatOpenAI 构造参数」收在一处，
供两条编排链路共用：

- ``LLMService._call_with_retry`` 通过 ``CallPolicy.run`` 执行（INT / ANS / EXEC
  的 ``invoke_*`` 链路）；
- ``LLMService.agent_model()`` 供 ``create_agent`` 使用，其 SDK 层重试次数由
  同一个 ``CallPolicy`` 下发，避免「SDK 重试 × 本模块重试」叠加。

两者共用 ``LLMCallConfig`` 的超时与退避口径，但互相独立计数：前者由
``_call_with_retry`` 包裹，后者只由 SDK 内部重试，不会同时生效。
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from app.infrastructure.llm.config import LLMCallConfig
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
    callbacks: list[Any] | None = None,
    sdk_max_retries: int = 0,
) -> dict[str, Any]:
    """构造 ChatOpenAI 入参；两条链路唯一的参数来源。"""
    kwargs: dict[str, Any] = {
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "temperature": temperature,
        "timeout": config.timeout,
        # 由 CallPolicy 统一决定：invoke_* 链路关掉 SDK 重试，改由 run() 执行；
        # agent 链路没有 run() 包裹，按需由 SDK 承担同口径的传输层重试。
        "max_retries": max(0, int(sdk_max_retries)),
        "model_kwargs": {"stream_options": {"include_usage": True}},
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }
    if config.max_tokens is not None:
        kwargs["max_tokens"] = config.max_tokens
    if callbacks:
        kwargs["callbacks"] = list(callbacks)
    return kwargs


class CallPolicy:
    """一份策略对象，两处执行入口。"""

    def __init__(self, config: LLMCallConfig | None = None) -> None:
        self.cfg = config or LLMCallConfig()

    @property
    def sdk_max_retries(self) -> int:
        """仅作用于 create_agent 的裸 ChatOpenAI；默认 0 保持既有行为。"""
        return max(0, int(self.cfg.agent_max_retries))

    @property
    def allow_agent_fallback_on_first_error(self) -> bool:
        """首事件前失败时是否允许切备用端点；默认关闭，保持既有行为。"""
        return bool(self.cfg.agent_fallback_on_first_error)

    def backoff(self, attempt: int) -> float:
        base = min(
            self.cfg.retry_backoff_base * (2 ** (attempt - 1)),
            self.cfg.retry_backoff_max,
        )
        return base + random.uniform(0.0, self.cfg.retry_jitter)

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
                async with asyncio.timeout(self.cfg.timeout):
                    result = await make_coro()
                return result, attempt
            except Exception as exc:  # noqa: BLE001 - 统一做异常分类
                duration_ms = (time.perf_counter() - started) * 1000
                if attempt > self.cfg.max_retries or not is_retryable(exc):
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
