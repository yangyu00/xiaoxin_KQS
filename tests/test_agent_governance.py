"""ANS_LLM 共享治理：配额预扣/结算/退还、熔断、日志口径。

回归对象是**生产装配路径**：``GovernanceMiddleware.awrap_model_call`` →
``CallGovernor.begin/succeed/fail``，而非曾经的 callback 影子适配器。
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from app.agents.middleware_governance import GovernanceMiddleware
from app.bootstrap import AppContext
from app.core.llm_call_config import LLMCallConfig
from app.core.settings import Settings
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.errors import CircuitOpenError
from app.infrastructure.llm.governance import CallGovernor, LogContext, estimate_tokens, usage_of
from app.infrastructure.llm.policy import CallPolicy
from app.infrastructure.llm.ratelimit import LLMRateLimiter

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "ANS_LLM_FALLBACK_BASE_URL": "http://localhost:2/v1",
    "ANS_LLM_FALLBACK_API_KEY": "x",
    "ANS_LLM_FALLBACK_MODEL_NAME": "ans-fallback",
    "MINIO_HOST": "134.84.27.98",
    "MINIO_ACCESS_KEY": "x",
    "MINIO_SECRET_KEY": "x",
    "GBASE_USER": "x",
    "GBASE_PASSWORD": "x",
    "RUN_MODE": "PROD",
}


class _Response:
    def __init__(self, llm_output=None, generations=None):
        self.llm_output = llm_output or {}
        self.generations = generations or []


class _Gen:
    def __init__(self, meta):
        self.message = _Msg(meta)


class _Msg:
    def __init__(self, meta):
        self.usage_metadata = meta


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        system_message=SimpleNamespace(content="sys"),
        messages=[SimpleNamespace(content="x" * 40)],
        state={},
    )


class TestPureHelpers(unittest.TestCase):
    def test_estimate_tokens_matches_llm_service(self):
        prompts = ["a" * 40, "b" * 40]
        self.assertEqual(estimate_tokens(prompts), max(1, 80 // 4 + 8))

    def test_usage_of_two_shapes(self):
        self.assertEqual(
            usage_of(_Response(llm_output={"token_usage": {
                "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
            }})),
            {"input": 10, "output": 5, "total": 15},
        )
        self.assertEqual(
            usage_of(_Response(generations=[[_Gen({
                "input_tokens": 3, "output_tokens": 2, "total_tokens": 5,
            })]])),
            {"input": 3, "output": 2, "total": 5},
        )
        self.assertIsNone(usage_of(_Response()))


class TestProductionGovernance(unittest.TestCase):
    def _middleware(self, rpm=0, tpm=100, max_retries=0):
        limiter = LLMRateLimiter(rpm=rpm, tpm=tpm)
        breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=60)
        governor = CallGovernor(
            limiter=limiter, breaker=breaker, cache=object(),
            label="ANS_LLM", model="exec-model", endpoint="http://exec/v1",
        )
        middleware = GovernanceMiddleware(
            governor=governor,
            policy=CallPolicy(LLMCallConfig(max_retries=max_retries)),
        )
        return middleware, governor, limiter, breaker

    def test_success_settles_with_real_usage(self):
        middleware, governor, limiter, breaker = self._middleware()
        in_flight = []

        async def handler(request):
            # 一次模型调用期间，/ready 应能看到真实在途票据（含 prompts 维度）
            in_flight.append(governor.stats())
            return _Response(llm_output={"token_usage": {"total_tokens": 7}})

        asyncio.run(middleware.awrap_model_call(_request(), handler))
        assert in_flight == [{"precharged": 1, "started": 1, "prompts": 1}]
        self.assertEqual(governor.stats(), {"precharged": 0, "started": 0, "prompts": 0})
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        # 预扣 > 实际用量，桶按差额回补（不超过容量）
        self.assertAlmostEqual(limiter.stats()["tokens_available"], 100 - 7, delta=0.5)

    def test_error_refunds_fully_and_counts_failure(self):
        middleware, governor, limiter, breaker = self._middleware()

        async def handler(_request):
            assert governor.stats()["started"] == 1
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            asyncio.run(middleware.awrap_model_call(_request(), handler))
        self.assertEqual(governor.stats(), {"precharged": 0, "started": 0, "prompts": 0})
        self.assertEqual(breaker._failures, 1)
        self.assertAlmostEqual(limiter.stats()["tokens_available"], 100, delta=0.5)

    def test_breaker_open_short_circuits_model_call(self):
        middleware, governor, _, breaker = self._middleware()
        breaker.record_failure()
        breaker.record_failure()
        self.assertEqual(breaker.state, CircuitState.OPEN)

        async def handler(_request):
            raise AssertionError("熔断打开时不应调用模型")

        with self.assertRaises(CircuitOpenError):
            asyncio.run(middleware.awrap_model_call(_request(), handler))
        self.assertEqual(governor.stats(), {"precharged": 0, "started": 0, "prompts": 0})

    def test_begin_pairs_up_its_own_slot_on_quota_timeout(self):
        """内核 begin 的 try 块：配额等待超时自行退还半开名额，不留票据。"""
        breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=0.0, half_open_max=1)
        governor = CallGovernor(
            limiter=LLMRateLimiter(rpm=0, tpm=10, max_wait=0.0),
            breaker=breaker, label="ANS_LLM",
        )
        with self.assertRaises(TimeoutError):
            asyncio.run(governor.begin(10_000, LogContext(call_type="ANS_LLM"), key="k"))
        self.assertEqual(breaker._half_open_inflight, 0)
        self.assertEqual(governor.stats(), {"precharged": 0, "started": 0, "prompts": 0})

    def test_fail_writes_full_context_when_not_prelogged(self):
        """内核 fail 的未预记日志分支：完整上下文由唯一日志口径输出。"""
        class _Cap:
            def __init__(self):
                self.errors = []

            def opt(self, **_kwargs):
                return self

            def error(self, message, *_args, **_kwargs):
                self.errors.append(message)

            def info(self, *_args, **_kwargs):
                pass

            def warning(self, *_args, **_kwargs):
                pass

        cap = _Cap()
        governor = CallGovernor(
            limiter=LLMRateLimiter(rpm=0, tpm=100), breaker=CircuitBreaker(),
            label="ANS_LLM", logger=cap,
        )
        ticket = asyncio.run(governor.begin(
            10, LogContext(call_type="ANS_LLM", system_prompt="sys", user_input="usr"), key="k"
        ))
        asyncio.run(governor.fail(ticket, exc=RuntimeError("boom"), key="k"))
        assert len(cap.errors) == 1
        assert "usr" in cap.errors[0] and "RuntimeError: boom" in cap.errors[0]
        self.assertEqual(governor.stats(), {"precharged": 0, "started": 0, "prompts": 0})

    def test_shared_instances_across_int_ans_exec(self):
        """真实装配：INT / ANS / 备用端点共用 limiter 与 cache，breaker 各自独立。"""
        ctx = AppContext(Settings(FULL_ENV))
        governors = ctx.governors
        assert {"INT_LLM", "ANS_LLM", "ANS_LLM_FALLBACK"} <= set(governors)
        for governor in governors.values():
            self.assertIs(governor.limiter, ctx.llm_limiter)
            self.assertIs(governor.cache, ctx.llm_cache)
        self.assertIsNot(governors["INT_LLM"].breaker, governors["ANS_LLM"].breaker)
        self.assertIsNot(governors["ANS_LLM"].breaker, governors["ANS_LLM_FALLBACK"].breaker)


if __name__ == "__main__":
    unittest.main()
