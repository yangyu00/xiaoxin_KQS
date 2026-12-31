"""IS_SPEC_ANSWER 命中停止匹配关键词时的 logs 回传。

覆盖：服务层给出命中关键词、节点层按既有过程日志形状回传一条 logs、
未命中不回传、以及整条 custom stream 里过程日志与 make_node 节点日志的顺序。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.core.messages import OUT_OF_SCOPE
from app.core.tracing import bind_request_id, clear_request_id
from app.domain.names import NodeName
from app.domain.state import initial_state
from app.services.rule_match import RuleMatchService
from app.workflow import handlers
from app.workflow.tracking import NodeSpec, make_node

STOP_RULE = "过户,销户、携号转网"
RID = "spec-log-rid"
KEYWORD_LOG = "因命中停止匹配关键词: 销户，跳过后续检索直接进入答案生成"


def _service(stop_rule: str = STOP_RULE) -> RuleMatchService:
    service = RuleMatchService()
    # 规则文本来自固定知识 ID 的 RAG 取数；这里直接喂规则文本，不连外部服务。
    service._stop_question = AsyncMock(return_value=stop_rule)
    return service


def test_spec_answer_keyword_returns_the_matched_keyword():
    service = _service()
    assert asyncio.run(service.spec_answer_keyword("我想办理销户")) == "销户"
    assert asyncio.run(service.spec_answer_keyword("怎么查账单")) == ""
    assert asyncio.run(service.is_spec_answer("我想办理销户")) is True
    assert asyncio.run(service.is_spec_answer("怎么查账单")) is False


def test_keyword_and_bool_share_one_conclusion():
    service = _service("(欠费,停机)、/*1[3-9]\\d{9}*/")
    for query in ("欠费停机怎么办", "号码15000000000", "只是欠费", "无关问题"):
        keyword = asyncio.run(service.spec_answer_keyword(query))
        matched = asyncio.run(service.is_spec_answer(query))
        assert bool(keyword) is matched


def test_handler_emits_one_logs_event_with_matched_keyword():
    bind_request_id(RID)
    try:
        events: list[dict] = []
        ctx = SimpleNamespace(rule_match=_service())
        with patch("app.workflow.handlers.get_stream_writer", return_value=events.append):
            result = asyncio.run(
                handlers.is_spec_answer({"original_question": "我想办理销户"}, ctx)
            )
        assert result == {"final_answer": OUT_OF_SCOPE, "error": ""}
        assert events == [{
            "type": "logs",
            "current_node": NodeName.IS_SPEC_ANSWER,
            "node_state": "processing",
            "output": KEYWORD_LOG,
            "request_id": RID,
        }]
    finally:
        clear_request_id()


def test_handler_emits_no_process_log_when_no_match():
    bind_request_id(RID)
    try:
        events: list[dict] = []
        ctx = SimpleNamespace(rule_match=_service())
        with patch("app.workflow.handlers.get_stream_writer", return_value=events.append):
            result = asyncio.run(
                handlers.is_spec_answer({"original_question": "怎么查账单"}, ctx)
            )
        assert result == {"final_answer": "", "error": ""}
        assert events == []
    finally:
        clear_request_id()


def test_make_node_stream_has_keyword_log_before_node_logs():
    bind_request_id(RID)
    try:
        events: list[dict] = []
        ctx = SimpleNamespace(rule_match=_service())
        spec = NodeSpec(
            name=NodeName.IS_SPEC_ANSWER,
            handler=handlers.is_spec_answer,
            emit=("final_answer", "error"),
        )
        node = make_node(spec, ctx)
        with (
            patch("app.workflow.tracking.get_stream_writer", return_value=events.append),
            patch("app.workflow.handlers.get_stream_writer", return_value=events.append),
        ):
            patch_result = asyncio.run(node(initial_state(question="我想办理销户")))

        logs = [e for e in events if e.get("type") == "logs"]
        assert len(logs) == 2
        # 先回传关键词过程日志，再是 make_node 的冻结节点日志，形状互不干扰。
        assert logs[0] == {
            "type": "logs",
            "current_node": NodeName.IS_SPEC_ANSWER,
            "node_state": "processing",
            "output": KEYWORD_LOG,
            "request_id": RID,
        }
        assert logs[1]["node_duration"] >= 0.0
        assert logs[1]["request_id"] == RID
        assert logs[1]["final_answer"] == OUT_OF_SCOPE
        assert patch_result["final_answer"] == OUT_OF_SCOPE
    finally:
        clear_request_id()
