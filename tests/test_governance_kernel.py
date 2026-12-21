"""CallGovernor 状态机不变量：任意配对顺序下都不泄漏半开名额与 token 额度。"""
from __future__ import annotations

import asyncio

import pytest

from app.core.llm_call_config import LLMCallConfig
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.errors import CircuitOpenError
from app.infrastructure.llm.governance import CallGovernor, LogContext, estimate_tokens, usage_of
from app.infrastructure.llm.ratelimit import LLMRateLimiter


def _kernel(*, tpm=100, threshold=5, recovery=30.0, cfg=None):
    cfg = cfg or LLMCallConfig(cb_failure_threshold=threshold)
    limiter = LLMRateLimiter(rpm=0, tpm=tpm)
    breaker = CircuitBreaker(
        failure_threshold=threshold, recovery_timeout=recovery, half_open_max=1
    )
    gov = CallGovernor(limiter=limiter, breaker=breaker, cfg=cfg,
                       label="ANS_LLM", model="m", endpoint="http://x/v1")
    return gov, limiter, breaker


def _ctx() -> LogContext:
    return LogContext(call_type="invoke_json", system_prompt="sys", user_input="usr")


def test_begin_success_settles_quota_and_breaker():
    gov, limiter, breaker = _kernel()
    t = asyncio.run(gov.begin(estimate_tokens("sys", "usr"), _ctx(), key="k1",
                              prompts=["sys", "usr"]))
    assert gov.stats() == {"precharged": 1, "started": 1, "prompts": 1}
    asyncio.run(gov.succeed(t, usage={"input": 3, "output": 4, "total": 7}, key="k1"))
    assert gov.stats() == {"precharged": 0, "started": 0, "prompts": 0}
    assert breaker.state is CircuitState.CLOSED
    assert limiter.stats()["tokens_available"] == pytest.approx(100 - 7, abs=0.5)


def test_begin_failure_refunds_everything():
    gov, limiter, breaker = _kernel()
    t = asyncio.run(gov.begin(40, _ctx(), key="k"))
    asyncio.run(gov.fail(t, exc=RuntimeError("boom"), key="k", logged=True))
    assert limiter.stats()["tokens_available"] == pytest.approx(100, abs=0.5)
    assert breaker._failures == 1
    assert breaker._half_open_inflight == 0


def test_acquire_timeout_releases_checked_probe_slot():
    """check() 已占用半开名额，配额等待超时必须在 begin 内自行成对回收。"""
    gov, _limiter, breaker = _kernel(tpm=10, threshold=2, recovery=0.0)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    gov.limiter = LLMRateLimiter(rpm=0, tpm=10, max_wait=0.0)
    with pytest.raises(TimeoutError):
        asyncio.run(gov.begin(10_000, _ctx()))
    assert breaker._half_open_inflight == 0
    assert gov.stats() == {"precharged": 0, "started": 0, "prompts": 0}


def test_stale_ticket_settlement_never_leaks_slot_or_quota():
    """回调未成对（取消 / 流式中断 / TTL 清理）统一按失败结算。"""
    gov, limiter, breaker = _kernel(threshold=1, recovery=60.0)
    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    breaker._opened_at -= 100  # 进入可试探窗口
    t = asyncio.run(gov.begin(20, _ctx(), key="run-1", prompts=["p"]))
    assert breaker.state is CircuitState.HALF_OPEN
    assert breaker._half_open_inflight == 1
    assert asyncio.run(gov.settle_stale(t, key="run-1")) is True
    assert breaker._half_open_inflight == 0
    assert limiter.stats()["tokens_available"] == pytest.approx(100, abs=0.5)
    assert gov.stats() == {"precharged": 0, "started": 0, "prompts": 0}
    # 幂等：重复结算不重复记失败
    assert asyncio.run(gov.settle_stale(t, key="run-1")) is False


def test_settlement_is_idempotent():
    gov, limiter, breaker = _kernel()
    t = asyncio.run(gov.begin(20, _ctx(), key="k"))
    asyncio.run(gov.succeed(t, key="k", log=False))
    asyncio.run(gov.fail(t, key="k", logged=True))
    assert breaker._failures == 0
    assert limiter.stats()["tokens_available"] == pytest.approx(100, abs=0.5)


def test_content_failure_streak_opens_circuit_and_resets_on_good_output():
    gov, _limiter, breaker = _kernel(threshold=2)
    t = asyncio.run(gov.begin(1, _ctx()))
    asyncio.run(gov.succeed(t, log=False))
    gov.record_extra_failure()  # 传输成功会清零 _failures，脏输出单独累计
    assert breaker.state is CircuitState.CLOSED
    gov.note_content_success()
    gov.record_extra_failure()
    assert breaker.state is CircuitState.CLOSED  # 中间有合格输出，streak 归零
    gov.record_extra_failure()
    assert breaker.state is CircuitState.OPEN


def test_circuit_open_short_circuits_begin():
    gov, _limiter, breaker = _kernel(threshold=1, recovery=60.0)
    breaker.record_failure()
    with pytest.raises(CircuitOpenError):
        asyncio.run(gov.begin(1, _ctx()))
    assert breaker._half_open_inflight == 0


def test_real_context_exposes_same_ready_governance_shape():
    """/ready 的 agent_governance 字段在换用 CallGovernor 后键集合不变。"""
    from app.bootstrap import AppContext
    from app.core.settings import Settings

    ctx = AppContext(Settings({
        "INT_LLM_BASE_URL": "http://localhost:1/v1", "INT_LLM_API_KEY": "x",
        "INT_LLM_MODEL_NAME": "m", "ANS_LLM_BASE_URL": "http://localhost:1/v1",
        "ANS_LLM_API_KEY": "x", "ANS_LLM_MODEL_NAME": "m",
        "MINIO_ACCESS_KEY": "x", "MINIO_SECRET_KEY": "x",
        "GBASE_USER": "x", "GBASE_PASSWORD": "x", "RUN_MODE": "PROD",
    }))
    assert sorted(ctx.governance.stats()) == ["precharged", "prompts", "started"]
    assert ctx.governance.stats() == {"precharged": 0, "started": 0, "prompts": 0}
    # 治理内核与 Agent 中间件是同一个实例，就绪探针看到的就是真实状态
    assert ctx.exec_agent.governance_middleware.governor is ctx.governance


def test_usage_shapes_are_unified():
    from types import SimpleNamespace

    assert usage_of(SimpleNamespace(usage_metadata={
        "input_tokens": 1, "output_tokens": 2, "total_tokens": 3,
    })) == {"input": 1, "output": 2, "total": 3}
    assert usage_of(SimpleNamespace(llm_output={"token_usage": {
        "prompt_tokens": 4, "completion_tokens": 5, "total_tokens": 9,
    }})) == {"input": 4, "output": 5, "total": 9}
    msg = SimpleNamespace(usage_metadata={
        "input_tokens": 6, "output_tokens": 7, "total_tokens": 13,
    })
    assert usage_of(SimpleNamespace(result=[msg])) == {"input": 6, "output": 7, "total": 13}
    assert usage_of(SimpleNamespace()) is None
