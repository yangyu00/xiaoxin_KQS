"""外部大模型调用的唯一出口。

从 ``app/services`` 独立出来，因为这里没有任何业务算法，只有客户端构造与
调用基础设施：传输层重试 / 超时、内容级重试、全局配额、响应缓存与并发幂等、
熔断与备用端点、结构化输出校验、调用计量与全链路日志。

失败行为：
- 传输异常：按策略重试，耗尽后写完整错误日志并上抛，由工作流节点兜底；
- JSON 不可解析 / 空文本 / 结构校验失败：内容级重试，耗尽后返回 fallback，
  该结果不写入缓存、不计入熔断成功（计入失败，使连续脏输出能触发切备用）；
- 流式中断：写日志后重抛；已向前端推送过内容时**不重试**，避免重复输出；
- 熔断打开：有备用端点则切备用，否则快速失败。

日志一律不含 api_key；每条日志由 loguru patcher 自动附带 request_id。
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger
from pydantic import BaseModel

from app.core import deadline as request_deadline
from app.core.llm_call_config import LLMCallConfig
from app.core.tracing import request_id
from app.infrastructure.llm.cache import ResponseCache, make_cache_key
from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.errors import (
    CircuitOpenError,
    LLMContentError,
    LLMContentExhaustedError,
    LLMValidationError,
)
from app.infrastructure.llm.governance import CallGovernor, LogContext, estimate_tokens, usage_of
from app.infrastructure.llm.policy import CallPolicy, build_chat_kwargs
from app.infrastructure.llm.ratelimit import LLMRateLimiter
from app.infrastructure.llm.structured import schema_hint, schema_signature, validate_parsed

T = TypeVar("T")


def _usage_of(response: Any) -> dict[str, int] | None:
    """兼容各口径的 usage 解析；唯一实现在治理内核。"""
    return usage_of(response)


def _content_of(response: Any) -> str:
    content = getattr(response, "content", "")
    if content is None:
        return ""
    return content if isinstance(content, str) else str(content)


class LLMService:
    """一个模型端点对应一个实例；全仓由 ``AppContext`` 集中装配。

    ``limiter`` / ``cache`` 由 AppContext 注入同一个共享实例，使 RPM / TPM
    额度与响应缓存在主端点和备用端点之间全局一致。
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        temperature: float = 0.1,
        config: LLMCallConfig | None = None,
        limiter: LLMRateLimiter | None = None,
        cache: ResponseCache | None = None,
        breaker: CircuitBreaker | None = None,
        governor: CallGovernor | None = None,
    ) -> None:
        # 仅保存排障所需的非敏感标识；api_key 不落盘、不写日志。
        self._model = model
        self._base_url = base_url
        self._temperature = temperature
        self._cfg = config or LLMCallConfig()
        self._policy = CallPolicy(self._cfg)
        self._api_key = api_key

        # invoke_* 链路关掉 SDK 重试，全部重试由 CallPolicy.run 统一执行，
        # 否则一次上游抖动会被放大成「SDK 重试 × 本模块重试」次请求。
        self.llm = ChatOpenAI(**self._chat_kwargs())

        self._limiter = limiter if limiter is not None else LLMRateLimiter(
            self._cfg.rpm, self._cfg.tpm
        )
        self._cache = cache if cache is not None else ResponseCache(
            enabled=self._cfg.cache_enabled,
            ttl=self._cfg.cache_ttl,
            max_entries=self._cfg.cache_max_entries,
        )
        self._breaker = breaker if breaker is not None else CircuitBreaker(
            failure_threshold=self._cfg.cb_failure_threshold,
            recovery_timeout=self._cfg.cb_recovery_timeout,
            half_open_max=self._cfg.cb_half_open_max,
        )
        # 同一端点只持一个治理状态机：AppContext 注入的实例同时给 invoke_* 链路
        # 与 Agent 中间件的 awrap_model_call 使用，_tickets / 连续脏输出计数 / 日志
        # 口径因此不再按链路分裂。未注入时（独立调用 / 契约测试）才自建。
        self._governor = governor or CallGovernor(
            limiter=self._limiter, breaker=self._breaker, cfg=self._cfg,
            label=model, model=model, endpoint=base_url,
            cache=self._cache, logger=lambda: logger,
        )
        self._fallback: LLMService | None = None

    def _chat_kwargs(self) -> dict[str, Any]:
        return build_chat_kwargs(
            base_url=self._base_url,
            model=self._model,
            api_key=self._api_key,
            temperature=self._temperature,
            config=self._cfg,
        )

    def agent_model(self) -> ChatOpenAI:
        """供 ``create_agent`` 使用的模型；恒为 ``self.llm``。

        ``create_agent`` 需要原生 ``bind_tools``，不能走 ``LLMService.invoke_*``，
        但 Agent 链路现由 ``GovernanceMiddleware.awrap_model_call`` 用同一份
        ``CallPolicy.run`` 包裹，因此 SDK 层重试不再在这里下发，避免
        「SDK 重试 × CallPolicy 重试」叠加上游压力。
        """
        return self.llm

    def set_fallback(self, service: LLMService | None) -> None:
        """设置备用端点；备用端点自身不再设置 fallback，避免递归。"""
        self._fallback = service

    @property
    def fallback(self) -> LLMService | None:
        return self._fallback

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    @property
    def limiter(self) -> LLMRateLimiter:
        return self._limiter

    @property
    def cache(self) -> ResponseCache:
        return self._cache

    @property
    def governor(self) -> CallGovernor:
        return self._governor

    # ---- 日志与纯函数：委托治理内核，口径唯一 ----

    def _header(self, call_type: str, attempt: int, duration_ms: float) -> str:
        return self._governor.header(call_type, attempt, duration_ms)

    def _log_failure(self, **kwargs: Any) -> None:
        self._governor.log_failure(**kwargs)

    def _log_success(self, **kwargs: Any) -> None:
        self._governor.log_success(**kwargs)

    # ---- 传输层重试骨架 ----

    def _backoff(self, attempt: int) -> float:
        return self._policy.backoff(attempt)

    def _on_retry(self, **kwargs: Any) -> None:
        self._governor.on_retry(**kwargs)

    async def _call_with_retry(
        self,
        make_coro: Callable[[], Awaitable[T]],
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
    ) -> tuple[T, int]:
        """委托 CallPolicy.run；重试口径与 agent 链路的 SDK 重试同源。"""
        return await self._policy.run(
            make_coro,
            call_type=call_type,
            system_prompt=system_prompt,
            user_input=user_input,
            on_failure=self._log_failure,
            on_retry=self._on_retry,
        )

    @staticmethod
    def _messages(system_prompt: str, user_input: str) -> list[Any]:
        return [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]

    @staticmethod
    def _estimate_tokens(system_prompt: str, user_input: str) -> int:
        """按字符数粗估输入 token；口径来自治理内核。"""
        return estimate_tokens(system_prompt, user_input)

    def _cache_key(
        self, call_type: str, system_prompt: str, user_input: str, signature: str
    ) -> str:
        return make_cache_key({
            "model": self._model,
            "base_url": self._base_url,
            "call_type": call_type,
            "system_prompt": system_prompt,
            "user_input": user_input,
            "temperature": self._temperature,
            "max_tokens": self._cfg.max_tokens,
            "signature": signature,
        })

    # ---- 单次原始调用（限流 + 传输层重试 + token 结算）----

    async def _invoke_raw(
        self, system_prompt: str, user_input: str, call_type: str
    ) -> tuple[str, dict[str, int] | None, float, int]:
        messages = self._messages(system_prompt, user_input)
        estimate = self._estimate_tokens(system_prompt, user_input)
        # 登记票据供 stats() 观测在途调用；成功 / 失败 / 取消都按同一 key 成对结算。
        key = object()
        ticket = await self._governor.begin(
            estimate, LogContext(call_type=call_type, system_prompt=system_prompt,
                                 user_input=user_input),
            key=key,
        )
        started = time.perf_counter()
        try:
            response, attempts = await self._call_with_retry(
                lambda: self.llm.ainvoke(messages),
                call_type=call_type,
                system_prompt=system_prompt,
                user_input=user_input,
            )
            usage = _usage_of(response)
            duration_ms = (time.perf_counter() - started) * 1000
            # 成功日志由 _execute_uncached 在内容解析通过后统一打一次；
            # 这里关掉 governor 的默认日志，避免同一次调用出现两条成功记录。
            await self._governor.succeed(
                ticket, usage=usage, attempt=attempts,
                duration_ms=duration_ms, key=key, log=False,
            )
            return _content_of(response), usage, duration_ms, attempts
        except BaseException:
            # CallPolicy.run 已通过 on_failure 打完整上下文日志；这里只做状态结算。
            # succeed 已 settled 时 fail 幂等返回，不会重复记失败。
            await self._governor.fail(ticket, logged=True, key=key)
            raise

    # ---- 内容解析与结构化校验 ----

    @staticmethod
    def _strip_code_fence(content: str) -> str:
        if content.startswith("```"):
            parts = content.split("```")
            content = parts[1] if len(parts) > 1 else parts[0]
            content = content.strip()
            # 只剥离开头的语言标签，不用 lstrip("json")（会误删 JSON 首字母）
            if content.lower().startswith("json"):
                content = content[4:].lstrip()
        return content

    def _parse(
        self,
        call_type: str,
        raw: str,
        response_model: type[BaseModel] | None,
        schema: dict[str, Any] | None,
    ) -> Any:
        if call_type == "invoke_text":
            content = raw.strip()
            if not content:
                raise LLMContentError("返回内容为空")
            return content
        content = self._strip_code_fence(raw.strip())
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, IndexError) as exc:
            raise LLMContentError(
                f"返回内容不是合法 JSON（{type(exc).__name__}）: {exc}"
            ) from exc
        return validate_parsed(
            parsed, response_model=response_model, schema=schema
        )

    # ---- 内容级重试 ----

    async def _execute_uncached(
        self,
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
        exhausted: Any,
        response_model: type[BaseModel] | None,
        schema: dict[str, Any] | None,
    ) -> Any:
        last_reason = ""
        for content_attempt in range(self._cfg.content_retries + 1):
            effective_user = user_input
            if content_attempt:
                effective_user = (
                    f"{user_input}\n\n[系统提示] 上一次返回不满足要求（{last_reason}）。"
                    "请严格按输出要求重新输出，不要解释、不要 markdown 代码块。"
                )
            raw, usage, duration_ms, transport_attempts = await self._invoke_raw(
                system_prompt, effective_user, call_type
            )
            try:
                value = self._parse(call_type, raw, response_model, schema)
            except (LLMContentError, LLMValidationError) as exc:
                last_reason = str(exc)
                self._log_failure(
                    call_type=call_type,
                    system_prompt=system_prompt,
                    user_input=effective_user,
                    reason=last_reason,
                    raw_content=raw,
                    exc=exc,
                    attempt=transport_attempts,
                    duration_ms=duration_ms,
                )
                if content_attempt < self._cfg.content_retries:
                    logger.warning(
                        "LLM 内容级重试 | 类型={} | 模型={} | 请求ID={} | 第{}/{}次 | 原因={}",
                        call_type,
                        self._model,
                        request_id(),
                        content_attempt + 1,
                        self._cfg.content_retries + 1,
                        last_reason,
                    )
                    continue
                # 交给 _execute 统一收口：不缓存、计熔断失败、再转成公共 API 的兜底值。
                raise LLMContentExhaustedError(
                    f"内容级重试耗尽：{last_reason}", exhausted
                ) from exc
            self._governor.note_content_success()
            self._log_success(
                call_type=call_type,
                attempt=transport_attempts,
                duration_ms=duration_ms,
                usage=usage,
            )
            return value
        raise AssertionError("unreachable")  # pragma: no cover - 循环必定 return / raise

    # ---- 熔断 / 缓存 / 幂等 编排 ----

    async def _delegate_to_fallback(
        self,
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
        fallback: Any,
        response_model: type[BaseModel] | None,
        schema: dict[str, Any] | None,
    ) -> Any:
        assert self._fallback is not None
        logger.warning(
            "LLM 主端点熔断，切换备用端点 | 类型={} | 请求ID={} | 主模型={} | 备用模型={}",
            call_type,
            request_id(),
            self._model,
            self._fallback._model,
        )
        if call_type == "invoke_json":
            return await self._fallback.invoke_json(
                system_prompt, user_input,
                fallback=fallback, response_model=response_model, schema=schema,
            )
        return await self._fallback.invoke_text(system_prompt, user_input)

    async def _execute(
        self,
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
        exhausted: Any,
        response_model: type[BaseModel] | None,
        schema: dict[str, Any] | None,
    ) -> Any:
        hint = (
            schema_hint(response_model=response_model, schema=schema)
            if self._cfg.structured_prompt_hint
            else ""
        )
        effective_system = system_prompt + hint
        signature = schema_signature(response_model=response_model, schema=schema)
        key = self._cache_key(call_type, effective_system, user_input, signature)

        async def produce() -> Any:
            return await self._execute_uncached(
                call_type=call_type,
                system_prompt=effective_system,
                user_input=user_input,
                exhausted=exhausted,
                response_model=response_model,
                schema=schema,
            )

        try:
            result = await self._cache.get_or_run(key, produce)
        except LLMContentExhaustedError as exc:
            # producer 抛异常时 get_or_run 不会 put()，并发等待者收到同一异常，
            # 因此「脏输出 → 空兜底」不会被缓存进 TTL，也不会骗过熔断器。
            # 模型调用本身成功（governor 已 succeed），这里补记一次失败：
            # 连续脏输出达到阈值后即可切备用端点，而非永久返回空兜底。
            self._governor.record_extra_failure()
            return exc.exhausted
        except CircuitOpenError:
            # begin() 在熔断打开时快速失败；有备用端点则切备用（不占主端点名额）。
            if self._fallback is not None:
                return await self._delegate_to_fallback(
                    call_type=call_type,
                    system_prompt=system_prompt,
                    user_input=user_input,
                    fallback=exhausted,
                    response_model=response_model,
                    schema=schema,
                )
            raise
        # 其余异常的配额退还与熔断记账已由 governor.fail 完成，不在此重复。
        return result

    # ---- 公共 API ----

    async def invoke_json(
        self,
        system_prompt: str,
        user_input: str,
        fallback: Any | None = None,
        *,
        response_model: type[BaseModel] | None = None,
        schema: dict[str, Any] | None = None,
    ) -> Any:
        """调用模型并解析 JSON；可附加 pydantic / JSON Schema 校验。

        未启用校验时返回任意 JSON 值（对象或数组）。
        """
        return await self._execute(
            call_type="invoke_json",
            system_prompt=system_prompt,
            user_input=user_input,
            exhausted=fallback if fallback is not None else {},
            response_model=response_model,
            schema=schema,
        )

    async def invoke_text(self, system_prompt: str, user_input: str) -> str:
        return await self._execute(
            call_type="invoke_text",
            system_prompt=system_prompt,
            user_input=user_input,
            exhausted="",
            response_model=None,
            schema=None,
        )

    async def _stream_chunks(
        self,
        system_prompt: str,
        user_input: str,
        stats: dict[str, Any],
    ) -> AsyncIterator[str]:
        """流式调用；逐块产出文本，并把最终 usage / 尝试次数写回 stats。

        - 首包前失败（连接/超时/5xx/429）：按策略重试，此时还没有内容推给前端；
        - 已产出内容后失败：只记录「已生成内容」并抛错，不重试，避免答案重复；
        - 单个 chunk 等待超过 ``stream_read_timeout`` 视为失败，防止 SSE 永久挂起。
        """
        messages = self._messages(system_prompt, user_input)
        attempt = 0
        while True:
            attempt += 1
            started = time.perf_counter()
            partial = ""
            emitted = False
            usage: dict[str, int] | None = None
            try:
                stream = self.llm.astream(messages)
                aiter_ = stream.__aiter__()
                while True:
                    try:
                        async with asyncio.timeout(
                            request_deadline.capped(self._cfg.stream_read_timeout)
                        ):
                            chunk = await aiter_.__anext__()
                    except StopAsyncIteration:
                        break
                    except TimeoutError as exc:
                        raise TimeoutError(
                            f"流式读取超过 {self._cfg.stream_read_timeout}s 未收到新 chunk"
                        ) from exc
                    chunk_usage = _usage_of(chunk)
                    if chunk_usage:
                        usage = chunk_usage
                    content = _content_of(chunk)
                    partial += content
                    # usage-only / 空内容块不算「已推送答案」，首包前失败仍可重试。
                    if content:
                        emitted = True
                        yield content
                stats["usage"] = usage
                stats["attempts"] = attempt
                self._log_success(
                    call_type="astream",
                    attempt=attempt,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    usage=usage,
                )
                return
            except Exception as exc:  # noqa: BLE001 - 统一做异常分类
                duration_ms = (time.perf_counter() - started) * 1000
                if not self._policy.should_retry(attempt, exc, emitted=emitted):
                    self._log_failure(
                        call_type="astream",
                        system_prompt=system_prompt,
                        user_input=user_input,
                        reason="流式生成失败",
                        partial_content=partial,
                        exc=exc,
                        attempt=attempt,
                        duration_ms=duration_ms,
                    )
                    raise
                delay = self._backoff(attempt)
                logger.warning(
                    "LLM 流式调用重试 | 类型=astream | 模型={} | 端点={} | 请求ID={} | "
                    "第{}/{}次 | 异常={}: {} | 退避={:.2f}s",
                    self._model,
                    self._base_url,
                    request_id(),
                    attempt,
                    self._cfg.max_retries + 1,
                    type(exc).__name__,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

    async def invoke_stream(
        self, system_prompt: str, user_input: str
    ) -> AsyncIterator[str]:
        """流式调用公共入口：治理配对统一由 CallGovernor 完成，不缓存。"""
        estimate = self._estimate_tokens(system_prompt, user_input)
        key = object()
        try:
            ticket = await self._governor.begin(
                estimate, LogContext(call_type="astream", system_prompt=system_prompt,
                                     user_input=user_input),
                key=key,
            )
        except CircuitOpenError:
            if self._fallback is not None:
                logger.warning(
                    "LLM 主端点熔断，流式切换备用端点 | 请求ID={} | 主模型={} | 备用模型={}",
                    request_id(), self._model, self._fallback._model,
                )
                async for chunk in self._fallback.invoke_stream(system_prompt, user_input):
                    yield chunk
                return
            raise

        stats: dict[str, Any] = {"usage": None, "attempts": 0}
        try:
            async for chunk in self._stream_chunks(system_prompt, user_input, stats):
                yield chunk
        except BaseException:
            # _stream_chunks 已写完整失败日志；这里只成对结算。
            await self._governor.fail(ticket, logged=True, key=key)
            raise
        else:
            # _stream_chunks 已写成功日志，避免重复 info。
            await self._governor.succeed(
                ticket, usage=stats["usage"], attempt=stats["attempts"],
                log=False, key=key,
            )
