"""本轮优化的护栏：请求级预算、端点级治理唯一实例、统一缓存内核、展示策略。

全部为纯逻辑 / 进程内测试，不连接任何外部服务。
"""
from __future__ import annotations

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import router
from app.bootstrap import AppContext
from app.core import deadline as request_deadline
from app.core.llm_call_config import LLMCallConfig
from app.core.settings import Settings
from app.domain.display_policy import (
    chart_for,
    display_content,
    form_table_type,
    pure_code,
)
from app.infrastructure.llm.cache import ResponseCache
from app.infrastructure.llm.governance import LogContext
from app.infrastructure.llm.policy import CallPolicy
from app.infrastructure.ttl_cache import SingleFlight, TTLCache

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "RUN_MODE": "PROD",
}


# ---- 请求级截止时间预算 ----


def test_deadline_cap_and_clear():
    assert request_deadline.remaining() is None
    assert request_deadline.capped(60.0) == 60.0
    try:
        request_deadline.bind_deadline(5.0)
        assert 0.0 < request_deadline.remaining() <= 5.0
        assert request_deadline.capped(60.0) <= 5.0
        assert request_deadline.capped(1.0) <= 1.0
    finally:
        request_deadline.clear_deadline()
    assert request_deadline.remaining() is None
    assert request_deadline.capped(3.0) == 3.0


def test_deadline_is_visible_in_child_tasks_but_local_to_context():
    async def main():
        request_deadline.bind_deadline(30.0)

        async def child():
            seen = request_deadline.remaining()
            request_deadline.clear_deadline()  # 只清子任务的 context 副本
            return seen

        seen = await asyncio.create_task(child())
        return seen, request_deadline.remaining()

    try:
        seen, parent_left = asyncio.run(main())
        assert seen is not None and 0 < seen <= 30
        assert parent_left is not None  # 父 context 不受子任务 clear 影响
    finally:
        request_deadline.clear_deadline()


def test_call_policy_respects_request_deadline():
    """单次模型调用不得超过请求剩余预算，即便自身配置超时更长。"""
    async def main():
        request_deadline.bind_deadline(0.01)

        async def slow():
            await asyncio.sleep(1.0)
            return "never"

        return await CallPolicy(LLMCallConfig(max_retries=0, timeout=60.0)).run(
            slow, call_type="invoke_text", system_prompt="", user_input="",
            on_failure=lambda **_: None, on_retry=lambda **_: None,
        )

    try:
        try:
            asyncio.run(main())
        except TimeoutError:
            pass
        else:
            raise AssertionError("预算耗尽时 CallPolicy.run 应立即超时")
    finally:
        request_deadline.clear_deadline()


# ---- 端点级治理唯一实例 ----


def test_app_context_has_one_governor_per_endpoint():
    ctx = AppContext(Settings(FULL_ENV))
    try:
        assert set(ctx.governors) == {"INT_LLM", "ANS_LLM"}
        assert ctx.governors["ANS_LLM"] is ctx.governance
        # 普通生成、Agent 中间件与裸 LLMService 共用 ANS 主端点唯一状态机
        assert ctx.answer_llm.governor is ctx.governance
        assert ctx.exec_llm.governor is ctx.governance
        assert ctx.exec_agent.governance_middleware.governor is ctx.governance
        assert ctx.intention_llm.governor is ctx.governors["INT_LLM"]
        # 各端点共享配额，但熔断状态彼此独立
        assert ctx.governors["INT_LLM"].limiter is ctx.llm_limiter
        assert ctx.governance.limiter is ctx.llm_limiter
        assert ctx.governors["INT_LLM"].breaker is not ctx.governance.breaker
    finally:
        asyncio.run(ctx.http.aclose())


def test_fallback_governors_are_registered_and_isolated():
    env = {
        **FULL_ENV,
        "INT_LLM_FALLBACK_BASE_URL": "http://localhost:2/v1",
        "INT_LLM_FALLBACK_API_KEY": "fb",
        "INT_LLM_FALLBACK_MODEL_NAME": "fb-model",
        "ANS_LLM_FALLBACK_BASE_URL": "http://localhost:3/v1",
        "ANS_LLM_FALLBACK_API_KEY": "fb",
        "ANS_LLM_FALLBACK_MODEL_NAME": "fb-model",
    }
    ctx = AppContext(Settings(env))
    try:
        assert set(ctx.governors) == {
            "INT_LLM", "ANS_LLM", "INT_LLM_FALLBACK", "ANS_LLM_FALLBACK",
        }
        assert ctx.intention_llm.fallback.governor is ctx.governors["INT_LLM_FALLBACK"]
        assert ctx.answer_llm.fallback.governor is ctx.governors["ANS_LLM_FALLBACK"]
        assert ctx.exec_agent.fallback_governor is ctx.governors["ANS_LLM_FALLBACK"]
        assert ctx.governors["ANS_LLM_FALLBACK"].breaker is not ctx.governance.breaker
        assert ctx.governors["ANS_LLM_FALLBACK"].limiter is ctx.llm_limiter
    finally:
        asyncio.run(ctx.http.aclose())


def test_settle_stale_governors_recycles_unpaired_ticket():
    ctx = AppContext(Settings(FULL_ENV))
    try:
        governor = ctx.governance
        ticket = asyncio.run(governor.begin(10, LogContext(call_type="astream"), key="k"))
        assert governor.stats()["started"] == 1
        ticket.started -= 1000.0  # 确保 stale_keys(ttl=0) 稳定判定为超期
        recycled = asyncio.run(ctx.settle_stale_governors(ttl=0.0))
        assert recycled == 1
        assert ticket.settled
        assert governor.stats()["started"] == 0
        assert asyncio.run(ctx.settle_stale_governors(ttl=0.0)) == 0
    finally:
        asyncio.run(ctx.http.aclose())


def test_ready_exposes_all_governor_stats():
    class _Probe:
        async def probe(self): return True

    class _Ping:
        async def ping(self): return True

    class _Stats:
        def stats(self): return {}

    class _Gov:
        def stats(self): return {"precharged": 0, "started": 0, "prompts": 0}

        def stale_keys(self): return ["orphan"]

    class _Ctx:
        gbase, redis = _Probe(), _Ping()
        llm_cache = llm_limiter = governance = _Stats()
        governors = {"INT_LLM": _Gov(), "ANS_LLM": _Gov()}

    app = FastAPI()
    app.include_router(router)
    app.state.context = _Ctx()
    ready = TestClient(app).get("/ready")
    assert ready.status_code == 200  # 依赖均健康；仅检查新增观测字段的形状
    assert set(ready.json()["llm_governance"]) == {"INT_LLM", "ANS_LLM"}
    assert ready.json()["llm_governance"]["ANS_LLM"]["stale"] == 1


# ---- 统一缓存内核与 singleflight ----


def test_response_cache_reuses_ttl_cache_and_single_flight():
    cache = ResponseCache()
    assert isinstance(cache._cache, TTLCache)
    assert isinstance(cache._flight, SingleFlight)
    assert isinstance(TTLCache(ttl=1)._flight, SingleFlight)


def test_single_flight_dedups_and_broadcasts_stats():
    cache = ResponseCache()
    calls: list[int] = []

    async def producer():
        calls.append(1)
        await asyncio.sleep(0.01)
        return "value"

    async def main():
        return await asyncio.gather(*(cache.get_or_run("k", producer) for _ in range(4)))

    values = asyncio.run(main())
    assert values == ["value"] * 4
    assert len(calls) == 1
    assert cache.stats()["dedup_hits"] == 3
    assert cache.get("k") == "value"


# ---- 集中展示策略 ----


def test_display_policy_normalizes_codes_and_types():
    assert pure_code("接口-YESY_ZJYEBD") == "YESY_ZJYEBD"
    assert pure_code("能开-baoyuefei") == "baoyuefei"
    assert pure_code("未调用接口") == "未调用接口"
    assert pure_code(None) == ""
    assert form_table_type("接口-YESY_ZJYEBD") == 2
    assert form_table_type("能开-baoyuefei") == 3
    assert form_table_type("接口-普通查询") is None
    assert form_table_type(None) is None


def test_display_policy_chart_and_passthrough():
    chart = chart_for("接口-YESY_ZJYEBD", {"CHANGE_BALANCE": []})
    assert chart is not None and "charts" in chart
    assert chart_for("接口-普通查询", {"a": 1}) is None
    # 已重整的图表结构不会被二次重整
    assert display_content("接口-YESY_ZJYEBD", chart) is chart
    assert display_content("能开-baoyuefei", [{"a": 1}]) == [{"a": 1}]
