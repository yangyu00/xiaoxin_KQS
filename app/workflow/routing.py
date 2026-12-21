"""工作流分支决策。

条件边由 ``CONDITIONAL_ROUTES`` 声明，静态边由 ``STATIC_EDGES`` 声明，
由 ``graph.py`` 装配；``stuff_matched_qa`` 与 ``qa_match`` 共用 ``after_matched``。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from langgraph.graph import END

from app.domain.names import NodeName as N
from app.domain.state import GraphState

Route = Callable[[GraphState], str]
ENTRY_NODE = N.SKIP_CONNECTION


def after_skip_connection(state: GraphState) -> str:
    if state.get("final_answer"):
        return N.ANSWER_GENERATION
    if state.get("history_id"):
        return N.STUFF_MATCHED_QA
    return N.IS_SPEC_ANSWER


def after_matched(state: GraphState) -> str:
    """匹配完成后的公共分支（历史快捷路径与普通匹配路径共用）。"""
    if state.get("final_answer") is not None:
        return N.ANSWER_GENERATION
    if state.get("needs_redirection") is True:
        return N.REDIRECTION

    matched = state.get("matched_qa") or []
    if matched:
        if state.get("is_multi_api"):
            return N.MULTI_API if state.get("after_info_query") else N.INFO_QUERY
        if state.get("needs_info_query") is True:
            return N.INFO_QUERY
    return N.ANSWER_GENERATION


def after_is_spec_answer(state: GraphState) -> str:
    return N.ANSWER_GENERATION if state.get("final_answer") else N.ATTACHMENT_DATA_EXTRACT


def after_attachment_data_extract(state: GraphState) -> str:
    return N.ANSWER_GENERATION if state.get("final_answer") else N.PREPROCESS_QUERY


def after_rag_query(state: GraphState) -> str:
    return N.ANSWER_GENERATION if state.get("final_answer") is not None else N.CANDIDATE_SELECT


def after_candidate_select(state: GraphState) -> str:
    if state.get("just_get_similar_qa"):
        return N.GET_SIMILAR_QA
    if state.get("final_answer") is not None:
        return N.ANSWER_GENERATION
    if state.get("candidate_qa"):
        return N.QA_MATCH
    return N.ANSWER_GENERATION


def after_info_query(state: GraphState) -> str:
    return N.MULTI_API if state.get("is_multi_api") is True else N.ANSWER_GENERATION


def after_multi_api(state: GraphState) -> str:
    return N.REDIRECTION if state.get("needs_redirection") is True else END


@dataclass(frozen=True)
class ConditionalRoute:
    source: str
    route: Route
    targets: tuple[str, ...]


MATCH_BRANCHES = (
    N.REDIRECTION, N.INFO_QUERY, N.MULTI_API, N.ANSWER_GENERATION,
)

CONDITIONAL_ROUTES: tuple[ConditionalRoute, ...] = (
    ConditionalRoute(
        N.SKIP_CONNECTION, after_skip_connection,
        (N.IS_SPEC_ANSWER, N.STUFF_MATCHED_QA, N.ANSWER_GENERATION),
    ),
    ConditionalRoute(N.STUFF_MATCHED_QA, after_matched, MATCH_BRANCHES),
    ConditionalRoute(
        N.IS_SPEC_ANSWER, after_is_spec_answer,
        (N.ATTACHMENT_DATA_EXTRACT, N.ANSWER_GENERATION),
    ),
    ConditionalRoute(
        N.ATTACHMENT_DATA_EXTRACT, after_attachment_data_extract,
        (N.PREPROCESS_QUERY, N.ANSWER_GENERATION),
    ),
    ConditionalRoute(
        N.RAG_QUERY, after_rag_query, (N.CANDIDATE_SELECT, N.ANSWER_GENERATION)
    ),
    ConditionalRoute(
        N.CANDIDATE_SELECT, after_candidate_select,
        (N.QA_MATCH, N.ANSWER_GENERATION, N.GET_SIMILAR_QA),
    ),
    ConditionalRoute(N.QA_MATCH, after_matched, MATCH_BRANCHES),
    ConditionalRoute(
        N.INFO_QUERY, after_info_query, (N.MULTI_API, N.ANSWER_GENERATION)
    ),
    ConditionalRoute(N.MULTI_API, after_multi_api, (N.REDIRECTION, END)),
)

STATIC_EDGES: tuple[tuple[str, str], ...] = (
    (N.PREPROCESS_QUERY, N.RAG_QUERY),
    (N.ANSWER_GENERATION, N.ATTACHMENT_JUDGE),
    (N.GET_SIMILAR_QA, END),
    (N.REDIRECTION, END),
    (N.ATTACHMENT_JUDGE, END),
)
