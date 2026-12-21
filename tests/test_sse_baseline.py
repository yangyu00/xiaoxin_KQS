"""录制式 SSE 基线：治理重构（单内核 + awrap_model_call）前后 /ask 输出逐字一致。

与逐条映射测试互补：这里冻结**整条事件序列序列化后的字符串**，包含
字段插入顺序（``routes.py`` 用 ``json.dumps`` 按插入序输出）、事件顺序、
``formTable`` 的收尾时机与 ``[DONE]`` 结束行。
"""
from __future__ import annotations

import asyncio
import inspect
import json

import pytest

from app.agents.event_adapter import EventAdapter
from app.agents.middleware_governance import GovernanceMiddleware
from app.core.tracing import bind_request_id, clear_request_id

RID = "baseline-rid"


class AIMessageChunk:
    """令 type(token).__name__ == "AIMessageChunk" 成立的最小 duck type。"""

    def __init__(self, content):
        self.content = content


# 覆盖 EventAdapter 的全部分支：messages token / custom messages / warning /
# logs / tool_monitor / formTable / redirection 命中即 break。
CHUNKS = [
    ("messages", (AIMessageChunk("结论先行"), {})),
    ("custom", {"type": "messages", "content": "补充"}),
    ("custom", {"type": "warning", "content": "模型异常提示"}),
    ("custom", {"type": "logs", "content": "进入节点"}),
    ("custom", {
        "type": "tool_monitor", "tool_name": "get_zhice_info",
        "input_args": {"api_code": "X"}, "duration_ms": 1500.0,
        "response_data": {"code": 0},
    }),
    ("custom", {"type": "formTable", "answerType": 3, "content": [{"a": 1}]}),
    ("messages", (AIMessageChunk("。"), {})),
    ("custom", {
        "type": "redirection", "tool_name": "invoke_agent",
        "input_args": {"agent_name": "账单智能体"},
    }),
]

BASELINE_LINES = [
    'data: {"type": "answer_chunk", "current_node": "multi_api", "content": "结论先行", "request_id": "baseline-rid"}\n\n',
    'data: {"type": "answer_chunk", "current_node": "multi_api", "content": "补充", "request_id": "baseline-rid"}\n\n',
    'data: {"type": "answer_chunk", "current_node": "multi_api", "content": "模型异常提示", "request_id": "baseline-rid"}\n\n',
    'data: {"type": "logs", "current_node": "multi_api", "content": "进入节点", "request_id": "baseline-rid"}\n\n',
    'data: {"type": "logs", "current_node": "multi_api", "content": {"type": "tool_monitor", "tool_name": "get_zhice_info", "input_args": {"api_code": "X"}, "duration_ms": 1500.0, "response_data": {"code": 0}}, "request_id": "baseline-rid"}\n\n',
    'data: {"type": "answer_chunk", "current_node": "multi_api", "content": "。", "request_id": "baseline-rid"}\n\n',
    'data: {"type": "logs", "current_node": "multi_api", "content": {"type": "redirection", "tool_name": "invoke_agent", "input_args": {"agent_name": "账单智能体"}}, "request_id": "baseline-rid"}\n\n',
    'data: {"type": "formTable", "answerType": 3, "content": [{"a": 1}]}\n\n',
    'data: [DONE]\n\n',
]


def test_recorded_sse_stream_is_byte_for_byte_frozen():
    bind_request_id(RID)
    try:
        events: list[dict] = []
        adapter = EventAdapter(events.append)
        for mode, chunk in CHUNKS:
            if not adapter.consume(mode, chunk):
                break
        adapter.finish()
        lines = [f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events]
        lines.append("data: [DONE]\n\n")
        assert lines == BASELINE_LINES
        assert adapter.patch() == {
            "final_answer": "结论先行补充。",
            "needs_redirection": True,
            "redirection_uri": "账单",
        }
    finally:
        clear_request_id()


def test_single_governor_middleware_emits_no_sse_events():
    """治理中间件不得构造或改写 custom stream 事件。"""
    source = inspect.getsource(GovernanceMiddleware)
    assert "get_stream_writer" not in source
    assert "stream_events" not in source


def test_real_agent_graph_emits_no_extra_custom_events():
    """真实 create_agent 图在治理中间件下 custom 事件形状不变。"""
    pytest.importorskip("langchain.agents")
    from dataclasses import replace

    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from app.agents.middleware import ExecutorMiddleware
    from app.agents.tools import TOOLS
    from app.core.llm_call_config import LLMCallConfig
    from app.core.settings import Settings
    from app.infrastructure.llm.circuit_breaker import CircuitBreaker
    from app.infrastructure.llm.governance import CallGovernor
    from app.infrastructure.llm.policy import CallPolicy
    from app.infrastructure.llm.ratelimit import LLMRateLimiter

    class FakeToolModel(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    cfg = LLMCallConfig(max_retries=0)
    governor = CallGovernor(
        limiter=LLMRateLimiter(), breaker=CircuitBreaker(), cfg=cfg, label="ANS_LLM"
    )
    middleware = GovernanceMiddleware(
        governor=governor, policy=CallPolicy(replace(cfg, max_retries=0))
    )
    agent = create_agent(
        model=FakeToolModel(messages=iter([AIMessage(content="答案正文")])),
        tools=TOOLS,
        middleware=[middleware, ExecutorMiddleware(Settings({"RUN_MODE": "PROD"}))],
    )
    # 治理中间件组合进 model 节点内部，不新增独立图节点
    assert "model" in agent.get_graph().nodes
    assert not [n for n in agent.get_graph().nodes if "GovernanceMiddleware" in n]

    inp = {
        "user_query": "q", "additional_info": None, "zc_query_parameter": {},
        "nk_query_parameter": {}, "region_num": None, "main_sop": "SOP",
        "sop_cache": {}, "gateway": None,
    }

    async def collect():
        custom = []
        async for mode, chunk in agent.astream(inp, stream_mode=["messages", "custom"]):
            if mode == "custom":
                custom.append(chunk.get("type") if isinstance(chunk, dict) else type(chunk).__name__)
        return custom

    assert set(asyncio.run(collect())) <= {
        "messages", "logs", "warning", "error", "tool_monitor", "formTable", "redirection",
    }
    assert governor.stats() == {"precharged": 0, "started": 0, "prompts": 0}
    assert governor.breaker._half_open_inflight == 0
