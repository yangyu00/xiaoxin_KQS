"""外部大模型调用的唯一出口。

从 ``app/services`` 独立出来，因为这里没有任何业务算法，只有客户端构造、
JSON/文本/流式三类调用的公共样板、重试与超时策略、失败上下文日志和调用计量。

失败行为（与改造前保持一致，便于逐步替换）：
- 调用异常：按策略重试，耗尽后写完整错误日志并向上抛出，由工作流节点兜底；
- JSON 解析失败：写日志后返回 ``fallback``；
- 文本响应为空：写日志后返回空串；
- 流式中断：写日志后重抛。已向前端推送过内容时**不重试**，避免重复输出。

日志一律不含 api_key。
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger

from app.infrastructure.llm.config import LLMCallConfig
from app.infrastructure.llm.errors import is_retryable

T = TypeVar("T")


def _usage_of(response: Any) -> dict[str, int] | None:
    """兼容 LangChain usage_metadata 与 OpenAI token_usage 两种口径。"""
    meta = getattr(response, "usage_metadata", None)
    if isinstance(meta, dict) and meta:
        return {
            "input": int(meta.get("input_tokens", 0)),
            "output": int(meta.get("output_tokens", 0)),
            "total": int(meta.get("total_tokens", 0)),
        }
    resp_meta = getattr(response, "response_metadata", None)
    if isinstance(resp_meta, dict):
        usage = resp_meta.get("token_usage")
        if isinstance(usage, dict) and usage:
            return {
                "input": int(usage.get("prompt_tokens", 0)),
                "output": int(usage.get("completion_tokens", 0)),
                "total": int(usage.get("total_tokens", 0)),
            }
    return None


def _content_of(response: Any) -> str:
    content = getattr(response, "content", "")
    if content is None:
        return ""
    return content if isinstance(content, str) else str(content)


class LLMService:
    """一个模型端点对应一个实例；全仓由 ``AppContext`` 集中装配两个实例。"""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        temperature: float = 0.1,
        config: LLMCallConfig | None = None,
    ) -> None:
        # 仅保存排障所需的非敏感标识；api_key 不落盘、不写日志。
        self._model = model
        self._base_url = base_url
        self._cfg = config or LLMCallConfig()

        client_kwargs: dict[str, Any] = {
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "temperature": temperature,
            "timeout": self._cfg.timeout,
            # 关掉 SDK 自带重试，全部重试由 _call_with_retry 统一执行，
            # 否则一次上游抖动会被放大成「SDK 重试 × 本模块重试」次请求。
            "max_retries": 0,
            "model_kwargs": {"stream_options": {"include_usage": True}},
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        }
        if self._cfg.max_tokens is not None:
            client_kwargs["max_tokens"] = self._cfg.max_tokens
        if self._cfg.top_p is not None:
            client_kwargs["top_p"] = self._cfg.top_p
        if self._cfg.stop:
            client_kwargs["stop"] = list(self._cfg.stop)
        self.llm = ChatOpenAI(**client_kwargs)

    # ---- 日志 ----

    def _header(self, call_type: str, attempt: int, duration_ms: float) -> str:
        return (
            f"LLM 调用 | 类型={call_type} | 模型={self._model} | 端点={self._base_url} | "
            f"尝试={attempt}/{self._cfg.max_retries + 1} | 耗时={duration_ms:.0f}ms"
        )

    def _log_failure(
        self,
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
        reason: str,
        raw_content: str | None = None,
        partial_content: str | None = None,
        exc: BaseException | None = None,
        attempt: int = 1,
        duration_ms: float = 0.0,
    ) -> None:
        """LLM 无法正常返回时，把完整上下文写入错误日志（不含 api_key）。"""
        lines = [
            f"{self._header(call_type, attempt, duration_ms)} | 原因={reason}",
            "---- system_prompt ----",
            str(system_prompt),
            "---- user_input ----",
            str(user_input),
        ]
        if raw_content is not None:
            lines += ["---- 原始返回 ----", str(raw_content)]
        if partial_content is not None:
            lines += ["---- 已生成内容 ----", str(partial_content)]
        if exc is not None:
            lines.append(f"---- 异常 ----\n{type(exc).__name__}: {exc}")
        message = "\n".join(lines)

        if exc is not None:
            logger.opt(exception=exc).error(message)
        else:
            logger.error(message)

    def _log_success(
        self,
        *,
        call_type: str,
        attempt: int,
        duration_ms: float,
        usage: dict[str, int] | None,
    ) -> None:
        tokens = (
            f"输入={usage['input']} 输出={usage['output']} 合计={usage['total']}"
            if usage
            else "不可用（端点未返回 usage）"
        )
        logger.info(
            "LLM 调用成功 | 类型={} | 模型={} | 端点={} | 尝试={}/{} | 耗时={:.0f}ms | tokens={}",
            call_type,
            self._model,
            self._base_url,
            attempt,
            self._cfg.max_retries + 1,
            duration_ms,
            tokens,
        )

    # ---- 重试骨架 ----

    def _backoff(self, attempt: int) -> float:
        base = min(
            self._cfg.retry_backoff_base * (2 ** (attempt - 1)),
            self._cfg.retry_backoff_max,
        )
        return base + random.uniform(0.0, self._cfg.retry_jitter)

    async def _call_with_retry(
        self,
        make_coro: Callable[[], Awaitable[T]],
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
    ) -> T:
        """每次重试都通过工厂重新创建协程；不可重试异常直接上抛。"""
        started = time.perf_counter()
        attempt = 0
        while True:
            attempt += 1
            try:
                # 双保险：ChatOpenAI 的 timeout（request_timeout 别名）下发到 httpx，
                # 这里再用 asyncio.timeout 兜住整体耗时，避免 SDK 版本差异导致超时失效。
                async with asyncio.timeout(self._cfg.timeout):
                    return await make_coro()
            except Exception as exc:  # noqa: BLE001 - 统一做异常分类
                duration_ms = (time.perf_counter() - started) * 1000
                if attempt > self._cfg.max_retries or not is_retryable(exc):
                    self._log_failure(
                        call_type=call_type,
                        system_prompt=system_prompt,
                        user_input=user_input,
                        reason="模型调用异常",
                        exc=exc,
                        attempt=attempt,
                        duration_ms=duration_ms,
                    )
                    raise
                delay = self._backoff(attempt)
                logger.warning(
                    "LLM 调用重试 | 类型={} | 模型={} | 端点={} | 第{}/{}次 | "
                    "异常={}: {} | 退避={:.2f}s",
                    call_type,
                    self._model,
                    self._base_url,
                    attempt,
                    self._cfg.max_retries + 1,
                    type(exc).__name__,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

    @staticmethod
    def _messages(system_prompt: str, user_input: str) -> list[Any]:
        return [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]

    # ---- 公共 API ----

    async def invoke_json(
        self,
        system_prompt: str,
        user_input: str,
        fallback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """调用模型并解析 JSON，自动剥离 markdown 代码块；失败返回 fallback。"""
        messages = self._messages(system_prompt, user_input)
        started = time.perf_counter()
        response = await self._call_with_retry(
            lambda: self.llm.ainvoke(messages),
            call_type="invoke_json",
            system_prompt=system_prompt,
            user_input=user_input,
        )
        content = _content_of(response).strip()
        usage = _usage_of(response)

        if content.startswith("```"):
            parts = content.split("```")
            content = parts[1] if len(parts) > 1 else parts[0]
            content = content.strip()
            # 只剥离开头的语言标签，不用 lstrip("json")（会误删 JSON 首字母）。
            if content.lower().startswith("json"):
                content = content[4:].lstrip()

        try:
            result = json.loads(content)
        except (json.JSONDecodeError, IndexError) as exc:
            self._log_failure(
                call_type="invoke_json",
                system_prompt=system_prompt,
                user_input=user_input,
                reason="返回内容不是合法 JSON",
                raw_content=content,
                exc=exc,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            return fallback or {}
        self._log_success(
            call_type="invoke_json",
            attempt=1,
            duration_ms=(time.perf_counter() - started) * 1000,
            usage=usage,
        )
        return result

    async def invoke_text(self, system_prompt: str, user_input: str) -> str:
        messages = self._messages(system_prompt, user_input)
        started = time.perf_counter()
        response = await self._call_with_retry(
            lambda: self.llm.ainvoke(messages),
            call_type="invoke_text",
            system_prompt=system_prompt,
            user_input=user_input,
        )
        content = _content_of(response).strip()
        duration_ms = (time.perf_counter() - started) * 1000
        if not content:
            self._log_failure(
                call_type="invoke_text",
                system_prompt=system_prompt,
                user_input=user_input,
                reason="返回内容为空",
                raw_content=content,
                duration_ms=duration_ms,
            )
            return content
        self._log_success(
            call_type="invoke_text",
            attempt=1,
            duration_ms=duration_ms,
            usage=_usage_of(response),
        )
        return content

    async def invoke_stream(
        self, system_prompt: str, user_input: str
    ) -> AsyncIterator[str]:
        """流式调用；逐块产出文本。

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
                        async with asyncio.timeout(self._cfg.stream_read_timeout):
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
                    emitted = True
                    yield content
                self._log_success(
                    call_type="astream",
                    attempt=attempt,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    usage=usage,
                )
                return
            except Exception as exc:  # noqa: BLE001 - 统一做异常分类
                duration_ms = (time.perf_counter() - started) * 1000
                if (
                    emitted
                    or attempt > self._cfg.max_retries
                    or not is_retryable(exc)
                ):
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
                    "LLM 流式调用重试 | 类型=astream | 模型={} | 端点={} | 第{}/{}次 | "
                    "异常={}: {} | 退避={:.2f}s",
                    self._model,
                    self._base_url,
                    attempt,
                    self._cfg.max_retries + 1,
                    type(exc).__name__,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
