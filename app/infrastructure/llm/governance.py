"""LLM 调用治理内核：配额预扣/结算、熔断记账、成功失败日志口径的唯一收口。

两条链路（``LLMService.invoke_*`` 与 ``create_agent`` 的模型调用中间件）不再各自
实现一套状态机：它们只在各自的时机调用 ``begin`` / ``succeed`` / ``fail``，
语义全部由本模块统一。

``Ticket`` 是唯一携带「已占用半开名额 / 已预扣 token / 日志上下文」的对象。
``begin(key=...)`` 登记到 ``_tickets``，既让 ``stats()`` 反映真实在途调用，也让
``stale_keys`` / ``settle_stale`` 能对未成对票据（回调生命周期异常）按失败结算，
避免泄漏半开名额与 token 额度。

生产链路刻意不做 TTL 自动结算：超过 ENTRY_TTL_SECONDS 的长流式调用仍可能正常
收尾，自动按失败结算会误记熔断失败、且真实 usage 无法结算。正常的取消 / 异常
路径由 ``begin`` 与 ``succeed`` / ``fail`` 的成对调用保证（见各调用点的 try 块）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from loguru import logger as _default_logger

from app.core.llm_call_config import LLMCallConfig
from app.core.log_context import clip_log_context
from app.core.tracing import request_id
from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.ratelimit import LLMRateLimiter

# 未成对 Ticket 的最长存活时间（秒）；由 ``settle_stale`` 统一按失败结算。
ENTRY_TTL_SECONDS = 120.0


def estimate_tokens(*parts: Any) -> int:
    """按字符数粗估输入 token；str 与 str 序列可混传。

    与调用链路无关的唯一口径，响应后用真实 usage 校正。
    """
    total = 0
    for part in parts:
        if isinstance(part, (list, tuple)):
            total += sum(len(str(item)) for item in part)
        elif part is not None:
            total += len(str(part))
    return max(1, total // 4 + 8)


def usage_of(response: Any) -> dict[str, int] | None:
    """兼容 LangChain / OpenAI 的全部 usage 口径，返回 input/output/total。"""
    meta = getattr(response, "usage_metadata", None)
    if isinstance(meta, dict) and meta:
        return {
            "input": int(meta.get("input_tokens", 0) or 0),
            "output": int(meta.get("output_tokens", 0) or 0),
            "total": int(meta.get("total_tokens", 0) or 0),
        }
    resp_meta = getattr(response, "response_metadata", None)
    if isinstance(resp_meta, dict):
        usage = resp_meta.get("token_usage")
        if isinstance(usage, dict) and usage:
            return {
                "input": int(usage.get("prompt_tokens", 0) or 0),
                "output": int(usage.get("completion_tokens", 0) or 0),
                "total": int(usage.get("total_tokens", 0) or 0),
            }
    llm_output = getattr(response, "llm_output", None) or {}
    if isinstance(llm_output, dict):
        for key in ("token_usage", "usage"):
            usage = llm_output.get(key)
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
    # create_agent 的 ModelResponse.result 是消息列表；usage 挂在末条 AI 消息上
    result = getattr(response, "result", None)
    if isinstance(result, (list, tuple)):
        for message in reversed(result):
            meta = getattr(message, "usage_metadata", None)
            if isinstance(meta, dict) and meta:
                return {
                    "input": int(meta.get("input_tokens", 0) or 0),
                    "output": int(meta.get("output_tokens", 0) or 0),
                    "total": int(meta.get("total_tokens", 0) or 0),
                }
    return None


@dataclass(frozen=True, slots=True)
class LogContext:
    """一次模型调用的日志上下文；不含凭据。"""

    call_type: str
    system_prompt: str = ""
    user_input: str = ""


@dataclass(slots=True)
class Ticket:
    """一次逻辑调用的治理凭据；``settled`` 保证结算幂等。"""

    ctx: LogContext
    started: float
    prompts: list[str] = field(default_factory=list)
    checked: bool = False
    precharged: int = 0
    settled: bool = False


class CallGovernor:
    """一份状态机，两条链路共用。

    ``logger`` 可由装配方注入，使既有日志捕获测试继续作用于调用方模块。
    """

    def __init__(
        self,
        *,
        limiter: LLMRateLimiter,
        breaker: CircuitBreaker,
        cfg: LLMCallConfig | None = None,
        label: str = "",
        model: str = "",
        endpoint: str = "",
        cache: Any = None,
        logger: Any = None,
        entry_ttl: float = ENTRY_TTL_SECONDS,
    ) -> None:
        self.limiter = limiter
        self.breaker = breaker
        self.cfg = cfg or LLMCallConfig()
        self.label = label or model
        self.model = model
        self.endpoint = endpoint
        # 共享实例仅用于可观测；流式不缓存，口径与 LLMService.invoke_stream 一致
        self.cache = cache
        # 调用方可传 provider（如 lambda: 模块级 logger），使运行时替换 logger
        # 仍能生效；直接传 logger 对象时按静态引用处理。
        self._logger_provider = logger if logger is not None else (lambda: _default_logger)
        self.entry_ttl = entry_ttl
        # 未成对 Ticket：key -> Ticket。两条链路可用任意可哈希 key（UUID / run_id 等）。
        self._tickets: dict[Any, Ticket] = {}
        self._content_streak = 0

    # ---- 日志（唯一格式口径）----

    def _log(self) -> Any:
        provider = self._logger_provider
        return provider() if callable(provider) else provider

    def header(self, call_type: str, attempt: int, duration_ms: float) -> str:
        return (
            f"LLM 调用 | 类型={call_type} | 模型={self.model} | 端点={self.endpoint} | "
            f"请求ID={request_id()} | 尝试={attempt}/{self.cfg.max_retries + 1} | "
            f"耗时={duration_ms:.0f}ms"
        )

    def log_success(
        self, *, call_type: str, attempt: int = 1, duration_ms: float = 0.0,
        usage: dict[str, int] | None = None,
    ) -> None:
        tokens = (
            f"输入={usage['input']} 输出={usage['output']} 合计={usage['total']}"
            if usage else "不可用（端点未返回 usage）"
        )
        self._log().info(
            "LLM 调用成功 | 类型={} | 模型={} | 端点={} | 请求ID={} | 尝试={}/{} | "
            "耗时={:.0f}ms | tokens={}",
            call_type, self.model, self.endpoint, request_id(),
            attempt, self.cfg.max_retries + 1, duration_ms, tokens,
        )

    def log_failure(
        self,
        *,
        call_type: str,
        system_prompt: str = "",
        user_input: str = "",
        reason: str,
        raw_content: str | None = None,
        partial_content: str | None = None,
        exc: BaseException | None = None,
        attempt: int = 1,
        duration_ms: float = 0.0,
    ) -> None:
        """LLM 无法正常返回时写完整上下文；可直接作为 ``CallPolicy.on_failure``。"""
        lines = [
            f"{self.header(call_type, attempt, duration_ms)} | 原因={reason}",
            "---- system_prompt ----",
            clip_log_context(system_prompt),
            "---- user_input ----",
            clip_log_context(user_input),
        ]
        if raw_content is not None:
            lines += ["---- 原始返回 ----", clip_log_context(raw_content)]
        if partial_content is not None:
            lines += ["---- 已生成内容 ----", clip_log_context(partial_content)]
        if exc is not None:
            lines.append(f"---- 异常 ----\n{type(exc).__name__}: {exc}")
        message = "\n".join(lines)
        if exc is not None:
            self._log().opt(exception=exc).error(message)
        else:
            self._log().error(message)

    def on_retry(self, *, call_type: str, attempt: int, exception: Exception, delay: float,
                 **_: Any) -> None:
        self._log().warning(
            "LLM 调用重试 | 类型={} | 模型={} | 端点={} | 请求ID={} | 第{}/{}次 | "
            "异常={}: {} | 退避={:.2f}s",
            call_type, self.model, self.endpoint, request_id(),
            attempt, self.cfg.max_retries + 1, type(exception).__name__, exception, delay,
        )

    # ---- 状态机：唯一的 begin / succeed / fail ----

    def _detach(self, ticket: Ticket, key: Any) -> None:
        if key is not None and self._tickets.get(key) is ticket:
            self._tickets.pop(key, None)

    async def begin(
        self, estimate: int, ctx: LogContext, *, key: Any = None,
        prompts: list[str] | None = None,
    ) -> Ticket:
        """占用熔断名额并预扣 token；任何失败都在此自行成对回收。"""
        ticket = Ticket(ctx=ctx, started=time.monotonic(), prompts=list(prompts or []))
        try:
            self.breaker.check()
            ticket.checked = True
            ticket.precharged = await self.limiter.acquire(estimate)
        except BaseException:
            if ticket.checked:
                # check() 已占用半开名额，配额等待超时不会有结束回调来释放。
                self.breaker.record_failure()
            ticket.settled = True
            raise
        if key is not None:
            self._tickets[key] = ticket
        return ticket

    async def succeed(
        self, ticket: Ticket, *, usage: dict[str, int] | None = None,
        attempt: int = 1, duration_ms: float | None = None, key: Any = None,
        log: bool = True,
    ) -> None:
        if ticket.settled:
            return
        await self.limiter.release(ticket.precharged, usage["total"] if usage else None)
        self.breaker.record_success()
        ticket.settled = True
        self._detach(ticket, key)
        if log:
            self.log_success(
                call_type=ticket.ctx.call_type, attempt=attempt,
                duration_ms=(
                    duration_ms if duration_ms is not None
                    else (time.monotonic() - ticket.started) * 1000
                ),
                usage=usage,
            )

    async def fail(
        self, ticket: Ticket, *, exc: BaseException | None = None,
        reason: str = "模型调用异常", attempt: int = 1,
        duration_ms: float | None = None, key: Any = None,
        raw_content: str | None = None, partial_content: str | None = None,
        logged: bool = False,
    ) -> None:
        if ticket.settled:
            return
        await self.limiter.release(ticket.precharged, None)
        self.breaker.record_failure()
        ticket.settled = True
        self._detach(ticket, key)
        if not logged:
            self.log_failure(
                call_type=ticket.ctx.call_type,
                system_prompt=ticket.ctx.system_prompt,
                user_input=ticket.ctx.user_input,
                reason=reason, exc=exc, attempt=attempt,
                duration_ms=(
                    duration_ms if duration_ms is not None
                    else (time.monotonic() - ticket.started) * 1000
                ),
                raw_content=raw_content, partial_content=partial_content,
            )

    def note_content_success(self) -> None:
        """模型输出通过本地解析/校验，连续脏输出计数归零。"""
        self._content_streak = 0

    def record_extra_failure(self) -> None:
        """内容级重试耗尽：不动配额、不重复打日志。

        模型传输本身成功（已 ``succeed``，会清零 breaker 的 ``_failures``），
        因此连续脏输出在这里单独累计；达到阈值直接打开熔断以切备用端点，
        而非永久返回空兜底。中间出现一次合格输出即由
        ``note_content_success`` 归零。
        """
        self._content_streak += 1
        if self._content_streak >= self.cfg.cb_failure_threshold:
            self.breaker.force_open()

    async def settle_stale(self, ticket: Ticket, *, key: Any = None,
                           exc: BaseException | None = None) -> bool:
        """未成对回调/请求级 Ticket 的统一回收：按失败结算，名额与额度都不泄漏。"""
        if ticket.settled:
            self._detach(ticket, key)
            return False
        await self.fail(ticket, exc=exc, reason="治理凭据未成对（TTL 清理）", key=key,
                        logged=True)
        self._log().warning(
            "LLM 治理凭据超期未成对，已按失败结算 | 类型={} | 模型={} | 请求ID={}",
            ticket.ctx.call_type, self.model, request_id(),
        )
        return True

    def stale_keys(self, *, now: float | None = None, ttl: float | None = None) -> list[Any]:
        current = time.monotonic() if now is None else now
        limit = self.entry_ttl if ttl is None else ttl
        return [k for k, t in self._tickets.items() if current - t.started > limit]

    def stats(self) -> dict[str, int]:
        """供 ``/ready`` 暴露进程级治理状态；键集合属于对外契约。"""
        tickets = [t for t in self._tickets.values() if not t.settled]
        return {
            "precharged": sum(1 for t in tickets if t.precharged),
            "started": len(tickets),
            "prompts": sum(1 for t in tickets if t.prompts),
        }
