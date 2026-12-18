"""LLM 调用基础设施测试：不连接任何外部服务。

覆盖全局配额、响应缓存 / 并发幂等、内容级重试、结构化校验、熔断与备用端点、
全链路 request_id，以及 AppContext 的共享依赖装配。
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import httpx
import pytest
from loguru import logger
from pydantic import BaseModel

from app.core import logging as logging_mod
from app.core.context import AppContext
from app.core.settings import Settings
from app.core.tracing import bind_request_id, clear_request_id, request_id
from app.infrastructure.llm import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    LLMRateLimiter,
    LLMService,
)
from app.infrastructure.llm import client as client_mod
from app.infrastructure.llm.config import LLMCallConfig
from app.infrastructure.llm.errors import is_retryable
from app.workflow import tracking as tracking_mod

BASE_URL = "http://llm.example/v1"
API_KEY = "SECRET-KEY-不应写入日志"


class FakeResponse:
    def __init__(self, content: str, usage: dict | None = None):
        self.content = content
        self.usage_metadata = usage


class FakeLLM:
    def __init__(self, contents=None, excs=None, *, delay: float = 0.0, usage=None):
        self.contents = list(contents or [])
        self.excs = list(excs or [])
        self.delay = delay
        self.usage = usage
        self.calls: list = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.excs:
            raise self.excs.pop(0)
        content = self.contents.pop(0) if self.contents else ""
        return FakeResponse(content, self.usage)


def make_service(fake, **overrides) -> LLMService:
    params = dict(max_retries=0, content_retries=0)
    params.update(overrides)
    with patch.object(client_mod, "ChatOpenAI", return_value=fake):
        return LLMService(
            base_url=BASE_URL,
            model="primary-model",
            api_key=API_KEY,
            config=LLMCallConfig(**params),
        )


def run(coro):
    return asyncio.run(coro)


class Selection(BaseModel):
    selected_index: int


ARRAY_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["candidate_index"],
        "properties": {"candidate_index": {"type": "integer"}},
    },
}

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "EXEC_LLM_BASE_URL": "http://localhost:1/v1",
    "EXEC_LLM_API_KEY": "exec-key",
    "EXEC_LLM_MODEL_NAME": "exec-model",
    "RUN_MODE": "PROD",
}


# ---- 全局 RPM / TPM 限流 ----


def test_rate_limiter_waits_when_rpm_exhausted():
    limiter = LLMRateLimiter(rpm=1, tpm=0)

    async def twice():
        await limiter.acquire(10)
        # 第二次需要等满 60 秒额度补充，用超时取消验证「确实在等待」
        await asyncio.wait_for(limiter.acquire(10), timeout=0.1)

    with pytest.raises(asyncio.TimeoutError):
        run(twice())
    assert limiter.wait_count >= 1


def test_rate_limiter_settles_tokens_with_real_usage():
    limiter = LLMRateLimiter(rpm=0, tpm=1000)

    async def settle():
        pre = await limiter.acquire(10)
        await limiter.release(pre, 40)  # 实际用了 40，多扣 30

    run(settle())
    assert limiter.stats()["tokens_available"] == 960.0


def test_rate_limiter_refunds_on_failure():
    limiter = LLMRateLimiter(rpm=0, tpm=1000)

    async def fail():
        pre = await limiter.acquire(10)
        await limiter.release(pre, None)

    run(fail())
    assert limiter.stats()["tokens_available"] == 1000.0


def test_rate_limiter_disabled_by_default():
    limiter = LLMRateLimiter()
    assert limiter.enabled is False
    assert run(limiter.acquire(10)) == 0


# ---- 响应缓存 / 并发幂等 ----


def test_cache_reuses_result_for_identical_prompt():
    fake = FakeLLM(contents=['{"a": 1}'])
    svc = make_service(fake, cache_enabled=True, cache_ttl=300)
    first = run(svc.invoke_json("sys", "usr"))
    second = run(svc.invoke_json("sys", "usr"))
    assert first == second == {"a": 1}
    assert len(fake.calls) == 1
    assert svc.cache.stats()["hits"] == 1


def test_cache_disabled_sends_every_call():
    fake = FakeLLM(contents=['{"a": 1}', '{"a": 2}'])
    svc = make_service(fake, cache_enabled=False)
    assert run(svc.invoke_json("sys", "usr")) == {"a": 1}
    assert run(svc.invoke_json("sys", "usr")) == {"a": 2}
    assert len(fake.calls) == 2


def test_inflight_calls_are_deduplicated():
    fake = FakeLLM(contents=['{"a": 1}'], delay=0.02)
    svc = make_service(fake, cache_enabled=False)  # 关缓存仍保留并发去重

    async def concurrent():
        return await asyncio.gather(
            svc.invoke_json("sys", "usr"),
            svc.invoke_json("sys", "usr"),
        )

    results = run(concurrent())
    assert results == [{"a": 1}, {"a": 1}]
    assert len(fake.calls) == 1
    assert svc.cache.stats()["dedup_hits"] == 1


def test_failed_call_is_not_cached():
    fake = FakeLLM(excs=[TimeoutError("t1"), TimeoutError("t2")])
    svc = make_service(fake)
    for _ in range(2):
        with pytest.raises(TimeoutError):
            run(svc.invoke_json("sys", "usr"))
    assert len(fake.calls) == 2
    assert svc.cache.stats()["entries"] == 0


def test_cache_key_separates_schema_signatures():
    from app.infrastructure.llm.cache import make_cache_key

    assert make_cache_key({"a": 1, "signature": "none"}) != make_cache_key(
        {"a": 1, "signature": "model:x.Selection"}
    )
    assert make_cache_key({"a": 1, "b": 2}) == make_cache_key({"b": 2, "a": 1})


# ---- 内容级重试 ----


def test_content_retry_recovers_from_invalid_json():
    fake = FakeLLM(contents=["not json", '{"ok": 1}'])
    svc = make_service(fake, content_retries=1)
    assert run(svc.invoke_json("sys", "usr", fallback={"ok": 0})) == {"ok": 1}
    assert len(fake.calls) == 2
    assert "上一次返回不满足要求" in fake.calls[1][1].content


def test_content_retry_exhausted_returns_fallback():
    fake = FakeLLM(contents=["bad", "bad"])
    svc = make_service(fake, content_retries=1)
    assert run(svc.invoke_json("sys", "usr", fallback={"decision": "ambiguous"})) == {
        "decision": "ambiguous"
    }
    assert len(fake.calls) == 2


def test_content_exhausted_fallback_is_not_cached_and_opens_circuit():
    """脏输出的兜底值不能进缓存，也不能被计成端点成功。"""
    fake = FakeLLM(contents=["bad", "bad"])
    svc = make_service(
        fake, content_retries=0, cb_failure_threshold=2, cache_enabled=True, cache_ttl=300
    )
    for _ in range(2):
        assert run(svc.invoke_json("sys", "usr", fallback={"fb": 1})) == {"fb": 1}
    assert len(fake.calls) == 2  # 第二次未命中缓存，确实重发了请求
    assert svc.cache.stats() == {
        "entries": 0, "inflight": 0, "hits": 0, "dedup_hits": 0
    }
    assert svc.breaker.state is CircuitState.OPEN


def test_content_exhaustion_can_switch_to_fallback_endpoint():
    primary = make_service(
        FakeLLM(contents=["bad"]), content_retries=0, cb_failure_threshold=1
    )
    fallback_fake = FakeLLM(contents=['{"ok": 1}'])
    with patch.object(client_mod, "ChatOpenAI", return_value=fallback_fake):
        fallback = LLMService(
            base_url=BASE_URL, model="fallback-model", api_key=API_KEY,
            config=LLMCallConfig(max_retries=0, content_retries=0),
        )
    primary.set_fallback(fallback)

    assert run(primary.invoke_json("sys", "usr", fallback={"fb": 0})) == {"fb": 0}
    assert primary.breaker.state is CircuitState.OPEN
    assert run(primary.invoke_json("sys", "usr", fallback={"fb": 0})) == {"ok": 1}
    assert len(fallback_fake.calls) == 1


def test_empty_text_is_retried_then_recovered():
    fake = FakeLLM(contents=["   ", "摘要文本"])
    svc = make_service(fake, content_retries=1)
    assert run(svc.invoke_text("sys", "usr")) == "摘要文本"
    assert len(fake.calls) == 2


# ---- 结构化输出 ----


def test_response_model_validation_triggers_content_retry():
    fake = FakeLLM(contents=['{"selected_index": "oops"}', '{"selected_index": 2}'])
    svc = make_service(fake, content_retries=1)
    result = run(svc.invoke_json("sys", "usr", response_model=Selection))
    assert result == {"selected_index": 2}
    assert len(fake.calls) == 2
    # 结构化约束注入 system prompt
    assert "输出必须满足以下 JSON Schema" in fake.calls[0][0].content


def test_response_model_failure_exhausted_returns_fallback():
    fake = FakeLLM(contents=['{"selected_index": "x"}', '{"selected_index": "y"}'])
    svc = make_service(fake, content_retries=1)
    result = run(
        svc.invoke_json(
            "sys", "usr", fallback={"selected_index": None}, response_model=Selection
        )
    )
    assert result == {"selected_index": None}


def test_json_schema_validation_accepts_array_result():
    fake = FakeLLM(contents=['[{"candidate_index": "x"}]', '[{"candidate_index": 1}]'])
    svc = make_service(fake, content_retries=1)
    result = run(svc.invoke_json("sys", "usr", schema=ARRAY_SCHEMA))
    assert result == [{"candidate_index": 1}]


def test_structured_hint_can_be_disabled():
    fake = FakeLLM(contents=['{"selected_index": 1}'])
    svc = make_service(fake, structured_prompt_hint=False)
    run(svc.invoke_json("sys", "usr", response_model=Selection))
    assert "输出结构约束" not in fake.calls[0][0].content


# ---- 熔断与备用端点 ----


def test_circuit_opens_and_routes_to_fallback():
    primary_fake = FakeLLM(excs=[TimeoutError("t1"), TimeoutError("t2")])
    primary = make_service(primary_fake, cb_failure_threshold=2)
    fallback_fake = FakeLLM(contents=['{"ok": 1}'])
    with patch.object(client_mod, "ChatOpenAI", return_value=fallback_fake):
        fallback = LLMService(
            base_url=BASE_URL, model="fallback-model", api_key=API_KEY,
            config=LLMCallConfig(max_retries=0, content_retries=0),
        )
    primary.set_fallback(fallback)

    for _ in range(2):
        with pytest.raises(TimeoutError):
            run(primary.invoke_json("sys", "usr"))
    assert primary.breaker.state is CircuitState.OPEN
    assert run(primary.invoke_json("sys", "usr")) == {"ok": 1}
    assert len(fallback_fake.calls) == 1
    assert len(primary_fake.calls) == 2  # 熔断期间未再打主端点


def test_circuit_open_without_fallback_fails_fast():
    fake = FakeLLM(excs=[TimeoutError("t1")])
    svc = make_service(fake, cb_failure_threshold=1)
    with pytest.raises(TimeoutError):
        run(svc.invoke_json("sys", "usr"))
    with pytest.raises(CircuitOpenError):
        run(svc.invoke_json("sys", "usr"))
    assert len(fake.calls) == 1


def test_circuit_half_open_recovers():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=30.0, half_open_max=1)
    breaker.record_failure()  # 达到阈值，熔断打开
    assert breaker.state is CircuitState.OPEN
    with pytest.raises(CircuitOpenError):
        breaker.check()
    # 用零恢复时间模拟"冷却结束"，check() 转半开并放行一次试探
    fast = CircuitBreaker(failure_threshold=1, recovery_timeout=0.0, half_open_max=1)
    fast.record_failure()
    fast.check()
    assert fast.state is CircuitState.HALF_OPEN
    fast.record_success()
    assert fast.state is CircuitState.CLOSED


def test_circuit_open_error_is_not_retryable():
    assert is_retryable(CircuitOpenError("x")) is False
    assert is_retryable(httpx.ConnectError("x")) is True


# ---- 全链路 request_id ----


def test_request_id_bind_validate_and_propagate_into_task():
    rid = bind_request_id("abc-123")
    assert rid == "abc-123" and request_id() == "abc-123"

    async def in_task():
        return request_id()

    async def spawn():
        return await asyncio.create_task(in_task())

    assert run(spawn()) == "abc-123"
    injected = bind_request_id("<script>alert(1)</script>")
    assert injected != "<script>alert(1)</script>"
    clear_request_id()
    assert request_id() == "-"


def test_logging_patcher_attaches_request_id():
    captured: list[str] = []
    logging_mod.configure_logging(log_to_file=False)
    handler_id = logger.add(
        captured.append, format="{extra[request_id]}:{message}", level="INFO"
    )
    try:
        bind_request_id("trace-xyz")
        logger.info("hello")
    finally:
        logger.remove(handler_id)
        clear_request_id()
    assert any(line.startswith("trace-xyz:hello") for line in captured)


def test_node_events_carry_request_id():
    emitted: list[dict] = []

    async def handler(state, ctx):
        return {"final_answer": "ok"}

    spec = tracking_mod.NodeSpec(
        name="unit_node", handler=handler, emit=("final_answer",)
    )
    with patch.object(
        tracking_mod, "get_stream_writer", return_value=emitted.append
    ):
        bind_request_id("rid-node")
        node = tracking_mod.make_node(spec, object())
        run(node({"final_answer": None}))
        clear_request_id()
    assert len(emitted) == 1
    assert emitted[0]["request_id"] == "rid-node"


# ---- AppContext 装配 ----


def test_app_context_shares_limiter_and_cache():
    ctx = AppContext(Settings(FULL_ENV))
    try:
        assert ctx.llm_limiter is ctx.intention_llm.limiter is ctx.answer_llm.limiter
        assert ctx.llm_cache is ctx.intention_llm.cache is ctx.answer_llm.cache
        assert ctx.intention_llm.fallback is None
        assert ctx.answer_llm.fallback is None
    finally:
        run(ctx.http.aclose())


def test_app_context_assembles_configured_fallback():
    env = {
        **FULL_ENV,
        "INT_LLM_FALLBACK_BASE_URL": "http://localhost:2/v1",
        "INT_LLM_FALLBACK_API_KEY": "fb-key",
        "INT_LLM_FALLBACK_MODEL_NAME": "fb-model",
    }
    ctx = AppContext(Settings(env))
    try:
        assert ctx.intention_llm.fallback is not None
        assert ctx.intention_llm.fallback._model == "fb-model"
        assert ctx.answer_llm.fallback is None
        # 备用端点与主端点共享配额
        assert ctx.intention_llm.fallback.limiter is ctx.llm_limiter
    finally:
        run(ctx.http.aclose())
