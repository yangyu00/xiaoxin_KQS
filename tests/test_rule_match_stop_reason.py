"""回归测试：规则过滤阶段各类排除候选时，原因仍按明确语义输出。"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import app.workflow.handlers as handlers
from app.services.rule_match import RuleMatchService


def _qa(index, question, pass_rule="", stop_rule="", access_key=None):
    return {
        "index": index,
        "access_key": access_key or f"ak-{index}",
        "question": question,
        "answer": "答案",
        "metadata": {"关键匹配": pass_rule, "停止匹配": stop_rule},
    }


QUERY = "我想办理停机和宽带报装"

# 覆盖规则过滤阶段全部四类静默排除 + 三类正常保留
QA_LIST = [
    _qa(0, "停机后如何复机", stop_rule="停机"),             # 命中停止匹配 -> 排除
    _qa(1, "如何缴费"),                                    # 无规则 -> 保留
    _qa(2, "宽带报装", pass_rule="宽带"),                  # 命中关键匹配 -> 保留
    _qa(3, "套餐变更", stop_rule="国际漫游"),              # 停止规则未命中 -> 保留
    _qa(4, "。。。"),                                      # 无意义 q -> 排除
    _qa(5, "国际漫游开通", pass_rule="5G套餐"),            # 关键匹配未命中 -> 排除
    _qa(6, "特定知识", access_key="202607071721250166"),   # 固定知识 ID 跳过 -> 排除
]

REASON_EMPTY = "因问题清洗后为空（无意义）排除的候选q: 。。。"
REASON_STOP = "因命中停止匹配规则排除的候选q: 停机后如何复机"
REASON_PASS = "因未命中关键匹配规则排除的候选q: 国际漫游开通"
REASON_SKIP_ID = "因固定知识ID跳过规则排除的候选q: 特定知识"

ALL_REASONS = [REASON_EMPTY, REASON_STOP, REASON_PASS, REASON_SKIP_ID]
KEPT_INDICES = [1, 2, 3]


def test_rule_match_collects_all_exclusion_reasons_and_keeps_legacy_signature():
    service = RuleMatchService()
    filtered, reasons = asyncio.run(service.rule_match_with_reasons(QA_LIST, QUERY))

    assert reasons == ALL_REASONS
    # 语义已纠正：不再出现「因不符合停止匹配规则」这类与代码相悖的措辞
    assert all("因不符合" not in r for r in reasons)
    assert [item["index"] for item in filtered] == KEPT_INDICES

    # 旧调用方（如 tests/manual/rule_match_smoke.py）的签名与行为不变
    legacy = asyncio.run(service.rule_match(QA_LIST, QUERY))
    assert [item["index"] for item in legacy] == KEPT_INDICES


def test_no_exclusion_produces_no_reason():
    service = RuleMatchService()
    kept_only = [
        _qa(0, "套餐变更", stop_rule="国际漫游"),
        _qa(1, "宽带报装", pass_rule="宽带"),
        _qa(2, "如何缴费"),
    ]
    filtered, reasons = asyncio.run(
        service.rule_match_with_reasons(kept_only, QUERY)
    )
    assert reasons == []
    assert [item["index"] for item in filtered] == [0, 1, 2]


def test_candidate_select_emits_all_reasons():
    class _RuleMatch:
        def __init__(self):
            self.service = RuleMatchService()

        async def rule_match_with_reasons(self, user_query, retrieved_qa):
            return await self.service.rule_match_with_reasons(retrieved_qa, user_query)

    class _RetrievedAdd:
        async def add_retrieved_with_reasons(self, user_query, retrieved_qa):
            return QA_LIST, []

    class _CandidateSelection:
        async def del_candidates(self, question, qa_list):
            return qa_list, []

        async def select_candidates_with_reasons(self, *args):
            return [], []

    class _Ctx:
        retrieved_add = _RetrievedAdd()
        rule_match = _RuleMatch()
        candidate_selection = _CandidateSelection()

    emitted = []
    state = {
        "original_question": QUERY,
        "cleaned_question": QUERY,
        "minimal_question": QUERY,
    }
    with patch.object(handlers, "get_stream_writer", return_value=emitted.append):
        asyncio.run(handlers.candidate_select(state, _Ctx()))

    reason_events = [e for e in emitted if e.get("output") in ALL_REASONS]
    assert [e["output"] for e in reason_events] == ALL_REASONS
    for event in reason_events:
        assert event["type"] == "logs"
        assert event["current_node"] == "candidate_select"
        assert event["node_state"] == "processing"
        assert event["request_id"]
    # 重构后统一的「过滤结果」事件仍然保留
    assert any(e.get("output", "").startswith("过滤结果：") for e in emitted)
