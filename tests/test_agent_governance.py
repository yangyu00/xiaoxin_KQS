"""ANS_LLM 共享治理：配额预扣/结算/退还、熔断、日志口径。"""
from __future__ import annotations

import asyncio
import unittest
from uuid import uuid4

from app.agents.governance import (
    GovernanceCallbackHandler,
    estimate_tokens,
    usage_of,
)
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.errors import CircuitOpenError
from app.infrastructure.llm.ratelimit import LLMRateLimiter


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


class TestGovernanceHandler(unittest.TestCase):
    def _handler(self, rpm=0, tpm=100):
        limiter = LLMRateLimiter(rpm=rpm, tpm=tpm)
        breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=60)
        handler = GovernanceCallbackHandler(
            limiter=limiter, breaker=breaker, cache=object(),
            model="exec-model", endpoint="http://exec/v1",
        )
        return handler, limiter, breaker

    def test_success_settles_with_real_usage(self):
        handler, limiter, breaker = self._handler()
        rid = uuid4()
        asyncio.run(handler.on_llm_start({}, ["x" * 40], run_id=rid))
        precharged = handler.governor._tickets[rid].precharged
        self.assertGreater(precharged, 0)
        asyncio.run(handler.on_llm_end(
            _Response(llm_output={"token_usage": {"total_tokens": 7}}), run_id=rid
        ))
        self.assertEqual(handler.stats()["precharged"], 0)
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        # 预扣 > 实际用量，桶按差额回补（不超过容量）
        self.assertAlmostEqual(limiter.stats()["tokens_available"], 100 - 7, delta=0.5)

    def test_error_refunds_fully_and_counts_failure(self):
        handler, limiter, breaker = self._handler()
        rid = uuid4()
        asyncio.run(handler.on_llm_start({}, ["x" * 40], run_id=rid))
        asyncio.run(handler.on_llm_error(RuntimeError("boom"), run_id=rid))
        self.assertEqual(handler.stats(), {"precharged": 0, "started": 0, "prompts": 0})
        self.assertEqual(breaker._failures, 1)
        self.assertAlmostEqual(limiter.stats()["tokens_available"], 100, delta=0.5)

    def test_breaker_open_short_circuits_start(self):
        handler, _, breaker = self._handler()
        breaker.record_failure()
        breaker.record_failure()
        self.assertEqual(breaker.state, CircuitState.OPEN)
        with self.assertRaises(CircuitOpenError):
            asyncio.run(handler.on_llm_start({}, ["x"], run_id=uuid4()))

    def test_shared_instances_across_int_ans_exec(self):
        """AppContext 注入同一 limiter/cache：切备用端点不会额度翻倍。"""
        shared = LLMRateLimiter(rpm=0, tpm=100)
        shared_cache = object()
        b1 = CircuitBreaker()
        b2 = CircuitBreaker()
        h1 = GovernanceCallbackHandler(limiter=shared, breaker=b1, cache=shared_cache)
        h2 = GovernanceCallbackHandler(limiter=shared, breaker=b2, cache=shared_cache)
        self.assertIs(h1.limiter, h2.limiter)
        self.assertIs(h1.cache, h2.cache)
        self.assertIsNot(h1.breaker, h2.breaker)


if __name__ == "__main__":
    unittest.main()
