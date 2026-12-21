"""Agent 链路治理回调的兼容适配器（薄层）。

治理状态机已收敛到 ``app.infrastructure.llm.governance.CallGovernor``；
本模块只把 LangChain 的 callback 生命周期翻译成 ``begin`` / ``succeed`` /
``fail`` 三个调用，不再维护 run_id → 临时字典、日志格式与记账逻辑。

新装配的 Agent 图使用 ``app.agents.middleware_governance.GovernanceMiddleware``
（``awrap_model_call`` 一等拦截点），本类保留供未迁移的调用上下文与既有
契约测试使用；两条链路共用同一个 ``CallGovernor`` 实例。
"""
from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.governance import (
    ENTRY_TTL_SECONDS,
    CallGovernor,
    LogContext,
    estimate_tokens,
    usage_of,
)
from app.infrastructure.llm.ratelimit import LLMRateLimiter

# 回调未成对（取消 / 重试 / 流式中断）时条目的最长存活时间；
# patch 本模块的常量即可在测试中缩短 TTL。

try:  # pragma: no cover - 生产环境必然走这一支
    from langchain_core.callbacks import AsyncCallbackHandler as _BaseCallbackHandler
except ImportError:  # 仅用于无 langchain_core 的纯逻辑测试环境
    class _BaseCallbackHandler:  # type: ignore[no-redef]
        pass


__all__ = [
    "ENTRY_TTL_SECONDS", "CallGovernor", "GovernanceCallbackHandler",
    "estimate_tokens", "usage_of",
]


class GovernanceCallbackHandler(_BaseCallbackHandler):
    def __init__(
        self,
        *,
        limiter: LLMRateLimiter,
        breaker: CircuitBreaker,
        cache: Any = None,
        model: str = "",
        endpoint: str = "",
        label: str = "ANS_LLM",
        governor: CallGovernor | None = None,
    ) -> None:
        self.label = label
        self.model = model
        self.endpoint = endpoint
        self.cache = cache
        self.governor = governor or CallGovernor(
            limiter=limiter, breaker=breaker, cache=cache,
            label=label, model=model, endpoint=endpoint,
        )
        self.limiter = self.governor.limiter
        self.breaker = self.governor.breaker

    @staticmethod
    def _key(run_id: Any) -> UUID:
        return run_id if isinstance(run_id, UUID) else UUID(str(run_id))

    async def prune(self) -> int:
        """回收超期未成对回调；统一按失败结算，名额与额度都不泄漏。"""
        now = time.monotonic()
        stale = [
            key for key, ticket in self.governor._tickets.items()
            if now - ticket.started > ENTRY_TTL_SECONDS
        ]
        for key in stale:
            ticket = self.governor._tickets.get(key)
            if ticket is not None:
                await self.governor.settle_stale(ticket, key=key)
        return len(stale)

    def stats(self) -> dict[str, int]:
        """供 /ready 与监控打点暴露进程级治理状态（键集合属于对外契约）。"""
        return self.governor.stats()

    async def on_llm_start(
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: Any,
        **kwargs: Any,
    ) -> None:
        key = self._key(run_id)
        await self.prune()
        await self.governor.begin(
            estimate_tokens(prompts),
            LogContext(call_type=self.label, user_input="\n".join(prompts)),
            key=key, prompts=list(prompts),
        )

    async def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        key = self._key(run_id)
        ticket = self.governor._tickets.get(key)
        if ticket is not None:
            await self.governor.succeed(ticket, usage=usage_of(response), key=key)

    async def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        key = self._key(run_id)
        ticket = self.governor._tickets.get(key)
        if ticket is not None:
            await self.governor.fail(ticket, exc=error, key=key, reason="模型调用异常")
