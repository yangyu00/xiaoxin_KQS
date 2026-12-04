"""工作流分支决策。

条件边由 ``CONDITIONAL_ROUTES`` 声明，静态边由 ``STATIC_EDGES`` 声明，
由 ``graph.py`` 装配；``stuff_matched_qa`` 与 ``qa_match`` 共用 ``after_matched``。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from langgraph.graph import END

from app.domain.state import GraphState

Route = Callable[[GraphState], str]
ENTRY_NODE = "skip_connection"


def after_skip_connection(state: GraphState) -> str:
    if state.get("final_answer"):
        return "answer_generation"
    if state.get("history_id"):
        return "stuff_matched_qa"
    return "is_spec_answer"


def after_matched(state: GraphState) -> str:
    """匹配完成后的公共分支（历史快捷路径与普通匹配路径共用）。"""
    if state.get("final_answer") is not None:
        return "answer_generation"
    if state.get("needs_redirection") is True:
        return "redirection"

    matched = state.get("matched_qa") or []
    if matched:
        if matched[0].get("matched_index", 0) > 900:
            return "troubleshoot"
        if state.get("is_multi_api"):
            return "multi_api" if state.get("after_info_query") else "info_query"
        if state.get("needs_info_query") is True:
            return "info_query"
    return "answer_generation"


def after_is_spec_answer(state: GraphState) -> str:
    return "answer_generation" if state.get("final_answer") else "attachment_data_extract"


def after_attachment_data_extract(state: GraphState) -> str:
    return "answer_generation" if state.get("final_answer") else "preprocess_query"


def after_rag_query(state: GraphState) -> str:
    return "answer_generation" if state.get("final_answer") is not None else "candidate_select"


def after_candidate_select(state: GraphState) -> str:
    if state.get("just_get_similar_qa"):
        return "get_similar_qa"
    if state.get("final_answer") is not None:
        return "answer_generation"
    if state.get("candidate_qa"):
        return "qa_match"
    return "troubleshoot"


def after_info_query(state: GraphState) -> str:
    return "multi_api" if state.get("is_multi_api") is True else "answer_generation"


def after_multi_api(state: GraphState) -> str:
    return "redirection" if state.get("needs_redirection") is True else END


@dataclass(frozen=True)
class ConditionalRoute:
    source: str
    route: Route
    targets: tuple[str, ...]


MATCH_BRANCHES = (
    "redirection", "info_query", "troubleshoot", "multi_api", "answer_generation",
)

CONDITIONAL_ROUTES: tuple[ConditionalRoute, ...] = (
    ConditionalRoute(
        "skip_connection", after_skip_connection,
        ("is_spec_answer", "stuff_matched_qa", "answer_generation"),
    ),
    ConditionalRoute("stuff_matched_qa", after_matched, MATCH_BRANCHES),
    ConditionalRoute(
        "is_spec_answer", after_is_spec_answer,
        ("attachment_data_extract", "answer_generation"),
    ),
    ConditionalRoute(
        "attachment_data_extract", after_attachment_data_extract,
        ("preprocess_query", "answer_generation"),
    ),
    ConditionalRoute("rag_query", after_rag_query, ("candidate_select", "answer_generation")),
    ConditionalRoute(
        "candidate_select", after_candidate_select,
        ("qa_match", "answer_generation", "get_similar_qa", "troubleshoot"),
    ),
    ConditionalRoute("qa_match", after_matched, MATCH_BRANCHES),
    ConditionalRoute("info_query", after_info_query, ("multi_api", "answer_generation")),
    ConditionalRoute("multi_api", after_multi_api, ("redirection", END)),
)

STATIC_EDGES: tuple[tuple[str, str], ...] = (
    ("preprocess_query", "rag_query"),
    ("answer_generation", "attachment_judge"),
    ("get_similar_qa", END),
    ("redirection", END),
    ("attachment_judge", END),
    ("troubleshoot", END),
)
