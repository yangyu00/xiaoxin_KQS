"""命中信息 messages 事件的统一口径：单接口 / 多接口共用一个构造入口。

冻结三件事：文本三项齐全、字段顺序与 processing 形状不变、
多接口分支在首个 answer_chunk 之前发出且不带 api_code_extend。
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from app.core.stream_events import (
    MULTI_API_INTERFACE,
    NO_CACHED_PHONE,
    emit_match_info,
    match_info_text,
)
from app.services.answer_generation import AnswerGenerationService
from app.workflow import handlers

KNOWLEDGE_ID = "202608281420088169"
PHONE = "13791573735"


def test_match_info_text_single_and_multi():
    assert match_info_text(
        KNOWLEDGE_ID, "接口-YESY_ZJYEBD", PHONE, api_code_extend="账单查询"
    ) == (
        f"知识ID: {KNOWLEDGE_ID}, 查询接口: 接口-YESY_ZJYEBD 账单查询, 缓存电话：{PHONE}"
    )
    # 多接口固定写「多接口」，不拼接扩展说明
    assert match_info_text(KNOWLEDGE_ID, MULTI_API_INTERFACE, PHONE) == (
        f"知识ID: {KNOWLEDGE_ID}, 查询接口: 多接口, 缓存电话：{PHONE}"
    )
    # 缺值口径：无缓存电话 / 未调用接口，且扩展说明为空时不留多余空格
    assert match_info_text("", "", None) == (
        f"知识ID: , 查询接口: 未调用接口, 缓存电话：{NO_CACHED_PHONE}"
    )


def test_emit_match_info_keeps_processing_shape_and_field_order():
    events: list[dict] = []
    emit_match_info(
        events.append,
        "multi_api",
        access_key=KNOWLEDGE_ID,
        api_code=MULTI_API_INTERFACE,
        cached_phone=PHONE,
        rid="rid-1",
    )
    assert list(events[0]) == [
        "type", "current_node", "node_state", "output", "request_id",
    ]
    assert events[0] == {
        "type": "messages",
        "current_node": "multi_api",
        "node_state": "processing",
        "output": f"知识ID: {KNOWLEDGE_ID}, 查询接口: 多接口, 缓存电话：{PHONE}",
        "request_id": "rid-1",
    }


class AIMessageChunk:
    """令 type(token).__name__ == "AIMessageChunk" 成立的最小 duck type。"""

    def __init__(self, content):
        self.content = content


class _Runner:
    def build_agent_input(self, state):
        return {"main_sop": "SOP"}

    async def astream(self, agent_input):
        yield "messages", (AIMessageChunk("答案"), {})


class _Ctx:
    exec_agent = _Runner()


def test_multi_api_emits_match_info_before_answer_chunk():
    events: list[dict] = []
    state = {
        "matched_qa": [{"access_key": KNOWLEDGE_ID}],
        "cached_phone": PHONE,
    }
    with (
        patch.object(handlers, "get_stream_writer", return_value=events.append),
        patch(
            "app.data_acquisition.party_interfaces.api_code_extend.get_api_code_extend"
        ) as extend,
    ):
        asyncio.run(handlers.multi_api(state, _Ctx()))

    assert events[0]["type"] == "messages"
    assert events[0]["current_node"] == "multi_api"
    assert events[0]["output"] == (
        f"知识ID: {KNOWLEDGE_ID}, 查询接口: 多接口, 缓存电话：{PHONE}"
    )
    assert "request_id" in events[0]
    assert events[1]["type"] == "answer_chunk"
    extend.assert_not_called()


def test_multi_api_without_cached_phone_reports_none():
    events: list[dict] = []
    state = {"matched_qa": [{"access_key": KNOWLEDGE_ID}]}
    with patch.object(handlers, "get_stream_writer", return_value=events.append):
        asyncio.run(handlers.multi_api(state, _Ctx()))
    assert events[0]["output"] == (
        f"知识ID: {KNOWLEDGE_ID}, 查询接口: 多接口, 缓存电话：{NO_CACHED_PHONE}"
    )


class _LLM:
    async def invoke_stream(self, system_prompt, user_input):
        yield "答案"


def _generate(extend_value: str, events: list[dict]):
    matched = [{
        "matched_index": 1, "access_key": KNOWLEDGE_ID,
        "api_code": "接口-YESY_ZJYEBD", "ref_info": {},
    }]
    retrieved = [{"answer": "SOP", "metadata": {}}]
    with (
        patch(
            "app.services.answer_generation.get_api_code_extend",
            new=AsyncMock(return_value=extend_value),
        ),
        patch(
            "app.services.answer_generation.get_stream_writer",
            return_value=events.append,
        ),
    ):
        return asyncio.run(
            AnswerGenerationService(_LLM()).generate_answer(
                "q", None, matched, retrieved, None, PHONE
            )
        )


def test_answer_generation_still_emits_match_info_with_extend():
    events: list[dict] = []
    _generate("账单查询", events)
    assert events[0]["type"] == "messages"
    assert events[0]["current_node"] == "answer_generation"
    assert events[0]["output"] == (
        f"知识ID: {KNOWLEDGE_ID}, 查询接口: 接口-YESY_ZJYEBD 账单查询, 缓存电话：{PHONE}"
    )
    assert events[1]["type"] == "answer_chunk"


def test_answer_generation_without_extend_has_no_dangling_space():
    events: list[dict] = []
    _generate("", events)
    assert events[0]["output"] == (
        f"知识ID: {KNOWLEDGE_ID}, 查询接口: 接口-YESY_ZJYEBD, 缓存电话：{PHONE}"
    )
