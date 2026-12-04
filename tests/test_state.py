"""初始状态工厂测试：确保两个接口拿到的是同一份完整、无缺键的状态。"""
from __future__ import annotations

from app.domain.state import GraphState, initial_state


def test_initial_state_covers_every_declared_key():
    assert set(initial_state(question="q")) == set(GraphState.__annotations__)


def test_initial_state_defaults():
    state = initial_state(question="怎么撤单")
    assert state["original_question"] == "怎么撤单"
    assert state["cached_phone"] == ""
    assert state["retrieved_qa"] == []
    assert state["candidate_qa"] == []
    assert state["matched_qa"] == []
    assert state["final_answer"] is None
    assert state["include_999"] is True
    assert state["just_get_similar_qa"] is False


def test_initial_state_for_the_two_endpoints():
    ask = initial_state(
        question="q", history_id="h", user_id="u", session_id="s", attachment="a"
    )
    similar = initial_state(
        question="q", just_get_similar_qa=True, region_num="531", include_999=False
    )

    assert ask["history_id"] == "h"
    assert ask["user_id"] == "u"
    assert ask["additional_info"] == "a"
    assert ask["just_get_similar_qa"] is False

    assert similar["just_get_similar_qa"] is True
    assert similar["region_num"] == "531"
    assert similar["include_999"] is False
    assert similar["history_id"] is None
