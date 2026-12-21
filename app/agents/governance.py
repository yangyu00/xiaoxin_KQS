"""ANS_LLM（Agent 链路）的治理回调：让 tool_calls 链路接入 KQS 统一治理。

为什么需要它：LLMService 不是 BaseChatModel，且其 invoke_* 会把响应压成
str / JSON / 文本 chunk，丢掉 tool_calls，不能直接传给 create_agent。
因此 create_agent 用 exec_llm.llm（与 answer_llm 同一模型端点的 ChatOpenAI），
再由本回调在 LangChain callback 生命周期里复用同一份 limiter / breaker /
cache 实例，并重放与 LLMService 同口径的成功 / 失败日志。

熔断切换由 handlers.multi_api 在节点层完成（callback 无法替换 model）；
check() 与 record_success/record_failure 的配对只在本模块收口，节点层只读预判。
本模块在 langchain_core 不可用时退化为普通类，便于零依赖单测。
"""
from __future__ import annotations

import time
from typing import Any
from uuid import UUID

from loguru import logger

from app.core.log_context import clip_log_context
from app.core.tracing import request_id
from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.ratelimit import LLMRateLimiter

# 回调未成对（取消 / 重试 / 流式中断）时条目的最长存活时间
ENTRY_TTL_SECONDS = 120.0

try:  # pragma: no cover - 生产环境必然走这一支
    from langchain_core.callbacks import AsyncCallbackHandler as _BaseCallbackHandler
except ImportError:  # 仅用于无 langchain_core 的纯逻辑测试环境
    class _BaseCallbackHandler:  # type: ignore[no-redef]
        pass


def estimate_tokens(prompts: list[str]) -> int:
    """与 LLMService._estimate_tokens 同一字符粗估口径。"""
    return max(1, sum(len(p) for p in prompts) // 4 + 8)


def usage_of(response: Any) -> dict[str, int] | None:
    """兼容 LangChain usage_metadata / llm_output.token_usage 两种口径。"""
    llm_output = getattr(response, "llm_output", None) or {}
    for key in ("token_usage", "usage"):
        usage = llm_output.get(key) if isinstance(llm_output, dict) else None
        if isinstance(usage, dict) and usage:
            return {
                "input": int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0),
                "output": int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0),
                "total": int(usage.get("total_tokens", 0) or 0),
            }
    generations = getattr(response, "generations", None) or []
    for group in generations:
        for gen in group or []:
            meta = getattr(getattr(gen, "message", None), "usage_metadata", None)
            if isinstance(meta, dict) and meta:
                return {
                    "input": int(meta.get("input_tokens", 0) or 0),
                    "output": int(meta.get("output_tokens", 0) or 0),
                    "total": int(meta.get("total_tokens", 0) or 0),
                }
    return None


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
    ) -> None:
        self.limiter = limiter
        self.breaker = breaker
        # 共享实例仅用于可观测；流式不缓存，口径与 LLMService.invoke_stream 一致
        self.cache = cache
        self.model = model
        self.endpoint = endpoint
        self.label = label
        self._precharged: dict[UUID, int] = {}
        self._started: dict[UUID, float] = {}
        self._prompts: dict[UUID, list[str]] = {}

    def _key(self, run_id: Any) -> UUID:
        return run_id if isinstance(run_id, UUID) else UUID(str(run_id))

    def _cleanup(self, key: UUID) -> None:
        """无条件移除 run_id 对应的全部临时条目。"""
        self._precharged.pop(key, None)
        self._started.pop(key, None)
        self._prompts.pop(key, None)

    def prune(self) -> int:
        """回收超期未成对回调的条目，返回清理数量；由 on_llm_start 顺带执行。"""
        now = time.monotonic()
        stale = [k for k, started in self._started.items() if now - started > ENTRY_TTL_SECONDS]
        for key in stale:
            self._cleanup(key)
        return len(stale)

    def stats(self) -> dict[str, int]:
        """供 /ready 与监控打点暴露进程级治理状态。"""
        return {
            "precharged": len(self._precharged),
            "started": len(self._started),
            "prompts": len(self._prompts),
        }

    async def on_llm_start(
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: Any,
        **kwargs: Any,
    ) -> None:
        key = self._key(run_id)
        self.prune()
        # perf_counter 与 monotonic 同源单调时钟，prune 的 TTL 判定可直接复用
        self._started[key] = time.monotonic()
        self._prompts[key] = list(prompts)
        # check() 是本链路唯一的半开名额占用点，与 on_llm_end / on_llm_error 的
        # record_success / record_failure 成对；start 抛错时 LangChain 不会再触发
        # 结束/错误回调，必须在这里自行回收临时条目，否则会滞留到 TTL 清理。
        checked = False
        try:
            self.breaker.check()
            checked = True
            self._precharged[key] = await self.limiter.acquire(estimate_tokens(prompts))
        except BaseException:
            if checked:
                # check() 已占用半开名额，但本次 start 未完成（如配额等待超时），
                # 不会有 on_llm_end / on_llm_error 来释放，必须在此成对记账。
                self.breaker.record_failure()
            self._cleanup(key)
            raise

    async def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        key = self._key(run_id)
        try:
            usage = usage_of(response)
            precharged = self._precharged.pop(key, 0)
            await self.limiter.release(precharged, usage["total"] if usage else None)
            self.breaker.record_success()
            tokens = (
                f"输入={usage['input']} 输出={usage['output']} 合计={usage['total']}"
                if usage else "不可用（端点未返回 usage）"
            )
            duration_ms = (time.monotonic() - self._started.get(key, time.monotonic())) * 1000
            logger.info(
                "LLM 调用成功 | 类型={} | 模型={} | 端点={} | 请求ID={} | "
                "耗时={:.0f}ms | tokens={}",
                self.label, self.model, self.endpoint, request_id(), duration_ms, tokens,
            )
        finally:
            # 结算链路自身抛错也不能留下悬挂条目
            self._cleanup(key)

    async def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        key = self._key(run_id)
        try:
            precharged = self._precharged.pop(key, 0)
            await self.limiter.release(precharged, None)
            self.breaker.record_failure()
            prompts = self._prompts.get(key, [])
            # 与 LLMService._log_failure 同格式：不含 api_key，带截断后的输入上下文
            logger.opt(exception=error).error(
                "LLM 调用 | 类型={} | 模型={} | 端点={} | 请求ID={} | 原因=模型调用异常\n"
                "---- prompts ----\n{}\n---- 异常 ----\n{}: {}",
                self.label, self.model, self.endpoint, request_id(),
                clip_log_context("\n".join(prompts)),
                type(error).__name__, error,
            )
        finally:
            self._cleanup(key)
