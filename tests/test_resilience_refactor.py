"""回归测试：请求级任务回收、SSE 心跳、就绪探针、超时与治理状态。"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes
from app.core.log_context import clip_log_context
from app.core.tasks import bind_request_tasks, cancel_request_tasks, spawn
from app.infrastructure.http import TimeoutPolicies
from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.governance import CallGovernor, LogContext
from app.infrastructure.llm.ratelimit import LLMRateLimiter

# ---------- 请求级后台任务注册表 ----------

def test_tasks_registered_in_child_task_are_cancelled_by_parent():
    """模拟 LangGraph 在子任务里 spawn：父层仍能看到并回收。"""
    async def _body():
        bind_request_tasks()  # HTTP 层绑定
        started = asyncio.Event()

        async def _child():
            async def _never():
                started.set()
                await asyncio.sleep(3600)

            spawn(_never())  # 子任务复制 ContextVar 中的同一集合对象
            await asyncio.sleep(3600)

        child = asyncio.create_task(_child())
        await asyncio.wait_for(started.wait(), timeout=1)
        cancelled = await cancel_request_tasks()  # 父层回收
        child.cancel()
        await asyncio.gather(child, return_exceptions=True)
        return cancelled

    assert asyncio.run(_body()) == 1


def test_cancel_request_tasks_is_idempotent():
    async def _body():
        bind_request_tasks()

        async def _never():
            await asyncio.sleep(3600)

        spawn(_never())
        assert await cancel_request_tasks() == 1
        assert await cancel_request_tasks() == 0

    asyncio.run(_body())


# ---------- SSE 心跳与收尾 ----------

class _SlowWorkflow:
    def __init__(self, events=1, delay=0.0, closed=None):
        self.events = events
        self.delay = delay
        self.closed = closed

    def astream(self, state, *, stream_mode, config=None):
        async def _gen():
            try:
                for i in range(self.events):
                    if self.delay:
                        await asyncio.sleep(self.delay)
                    yield {"type": "logs", "output": f"e{i}"}
            finally:
                if self.closed is not None:
                    self.closed.append(True)

        return _gen()


def _app(workflow, ctx=None):
    app = FastAPI()
    app.include_router(routes.router)
    app.state.workflow = workflow
    if ctx is not None:
        app.state.context = ctx
    return app


def test_ask_stream_emits_heartbeat_and_done():
    with patch.object(routes, "HEARTBEAT_INTERVAL_SECONDS", 0.01):
        client = TestClient(_app(_SlowWorkflow(events=1, delay=0.05)))
        with client.stream("POST", "/ask", json={"question": "q"}) as response:
            assert response.status_code == 200
            body = "".join(response.iter_text())
    assert "data: [DONE]" in body
    assert ": keep-alive" in body
    assert '"output": "e0"' in body


def test_ask_closes_workflow_stream_on_disconnect():
    closed = []
    client = TestClient(_app(_SlowWorkflow(events=1, delay=1.0, closed=closed)))
    with client.stream("POST", "/ask", json={"question": "q"}) as response:
        next(response.iter_lines())
    assert closed == [True]


def test_health_and_ready_shape():
    class _Gbase:
        async def probe(self): return True

    class _Redis:
        async def ping(self): return True

    class _Cache:
        def stats(self): return {"size": 0}

    class _Limiter:
        def stats(self): return {"rpm": 0, "tpm": 0}

    class _Gov:
        def stats(self): return {"precharged": 0, "started": 0, "prompts": 0}

    class _Ctx:
        gbase, redis = _Gbase(), _Redis()
        llm_cache, llm_limiter, governance = _Cache(), _Limiter(), _Gov()

    client = TestClient(_app(_SlowWorkflow(), ctx=_Ctx()))
    assert client.get("/health").json() == {
        "status": "healthy", "service": "knowledge-qa-system"
    }
    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"gbase": True, "redis": True}
    assert ready.json()["agent_governance"]["prompts"] == 0


def test_ready_degraded_when_dependency_down():
    class _Gbase:
        async def probe(self): return False

    class _Redis:
        async def ping(self): return True

    class _Stub:
        def stats(self): return {}

    class _Ctx:
        gbase, redis = _Gbase(), _Redis()
        llm_cache = llm_limiter = governance = _Stub()

    response = TestClient(_app(_SlowWorkflow(), ctx=_Ctx())).get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"


def test_ready_returns_503_without_context():
    assert TestClient(_app(_SlowWorkflow())).get("/ready").status_code == 503


# ---------- 超时策略 / 限流 / 日志截断 / 治理状态 ----------

def test_timeout_policy_total_overrides_read_write():
    t = TimeoutPolicies.RAG.timeout(total=12.0)
    assert t.read == 12.0 and t.write == 12.0 and t.connect == 5.0


@pytest.mark.parametrize("policy", [
    TimeoutPolicies.RAG, TimeoutPolicies.RAG_BY_IDS,
    TimeoutPolicies.INFO_QUERY, TimeoutPolicies.DOC2MD,
    TimeoutPolicies.KEYWORDS, TimeoutPolicies.AUX,
])
def test_all_policies_have_bounded_connect(policy):
    assert policy.timeout().connect <= 5.0


def test_rate_limiter_max_wait_raises():
    limiter = LLMRateLimiter(rpm=0, tpm=100, max_wait=0.01)
    with pytest.raises(TimeoutError):
        asyncio.run(limiter.acquire(10_000))


def test_clip_log_context_keeps_head_tail_and_short_text():
    assert clip_log_context("短文本") == "短文本"
    out = clip_log_context("A" * 3000)
    assert "已截断" in out and out.startswith("A") and out.endswith("A")


def test_governor_stale_settlement_and_stats():
    """内核是唯一的 TTL 口径；显式结算按失败收尾，名额与额度都不泄漏。"""
    limiter = LLMRateLimiter(rpm=0, tpm=100)
    breaker = CircuitBreaker()
    governor = CallGovernor(
        limiter=limiter, breaker=breaker, cache=object(), label="ANS_LLM"
    )
    ticket = asyncio.run(governor.begin(
        10, LogContext(call_type="astream"), key="k", prompts=["x"]
    ))
    assert governor.stats() == {"precharged": 1, "started": 1, "prompts": 1}
    assert governor.stale_keys(ttl=-1) == ["k"]
    assert asyncio.run(governor.settle_stale(ticket, key="k")) is True
    assert governor.stats() == {"precharged": 0, "started": 0, "prompts": 0}
    assert breaker._half_open_inflight == 0
    assert limiter.stats()["tokens_available"] == pytest.approx(100, abs=0.5)
    # 结算幂等：同一票据不会被重复记账
    assert asyncio.run(governor.settle_stale(ticket, key="k")) is False
