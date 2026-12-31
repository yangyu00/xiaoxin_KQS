"""P0 整改回归：冲突纠错与隐式契约显式化，不连接任何外部服务。

覆盖：NKClient 未知接口、流式配额等待失败的熔断成对记账、
时间预取槽跨 task 共享、NodeSpec 兜底一致性、final_answer 三态归一化。
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.tasks import bind_request_tasks, set_time_info, take_time_info
from app.domain.state import final_answer_text, has_final_answer, initial_state
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.client import LLMService
from app.workflow import routing
from app.workflow.nodes import NODE_SPECS
from app.workflow.tracking import NodeSpec


def test_nk_unknown_api_does_not_report_success():
    from app.data_acquisition.party_interfaces.nk import NKClient

    result = asyncio.run(NKClient().query("not_registered", {}))
    assert result["success"] is False
    assert result["data"] is None
    assert "不支持的能开接口名称" in result["error"]


class _FailingLimiter:
    """模拟配额等待超时：acquire 抛错，不应泄漏熔断半开名额。"""

    async def acquire(self, estimated_tokens: int) -> int:
        raise TimeoutError("配额等待超过上限")


def test_invoke_stream_acquire_failure_records_breaker_failure():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60)
    service = LLMService(
        base_url="http://localhost:1/v1",
        model="m",
        api_key="x",
        limiter=_FailingLimiter(),
        breaker=breaker,
    )

    async def _consume():
        return [chunk async for chunk in service.invoke_stream("sys", "user")]

    with pytest.raises(TimeoutError):
        asyncio.run(_consume())
    assert breaker.state == CircuitState.OPEN


def test_time_info_slot_is_shared_with_child_task():
    async def _body():
        bind_request_tasks()

        async def _pending():
            await asyncio.sleep(3600)

        async def _child():
            task = asyncio.create_task(_pending())
            set_time_info(task)  # 子任务里写入共享槽位
            return task

        child = asyncio.create_task(_child())
        spawned = await asyncio.wait_for(child, timeout=2)
        taken = take_time_info()  # 父 / 兄弟节点应能收割到同一个 Task
        assert taken is spawned
        assert take_time_info() is None  # 一次请求只收割一次
        taken.cancel()
        await asyncio.gather(taken, return_exceptions=True)
        return True

    assert asyncio.run(_body()) is True


def test_nodespec_rejects_on_error_outside_emit():
    async def handler(state, ctx):
        return {}

    with pytest.raises(ValueError, match="emit 白名单"):
        NodeSpec(
            name="unit", handler=handler,
            emit=("access_key",), on_error={"final_answer": "x"},
        )
    for spec in NODE_SPECS:
        assert set(spec.on_error) <= set(spec.emit), spec.name


def test_has_final_answer_normalizes_three_states():
    base = initial_state(question="q")
    assert not has_final_answer(base)
    assert not has_final_answer({**base, "final_answer": ""})
    assert not has_final_answer({**base, "final_answer": "  "})
    assert has_final_answer({**base, "final_answer": "答案"})
    assert final_answer_text(base) is None
    assert final_answer_text({**base, "final_answer": "答案"}) == "答案"

    # 空串统一表示「继续流程」，不再因节点写法不同而被当成已有答案
    assert routing.after_rag_query({**base, "final_answer": ""}) == "candidate_select"
    assert (
        routing.after_is_spec_answer({**base, "final_answer": ""})
        == "attachment_data_extract"
    )
    assert (
        routing.after_matched({
            **base, "final_answer": "", "matched_qa": [{}], "needs_info_query": True,
        })
        == "info_query"
    )
