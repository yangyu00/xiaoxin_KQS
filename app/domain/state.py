"""LangGraph 状态与初始状态构造。

``total=False`` 与 LangGraph 的「节点只返回部分字段」语义一致；
``initial_state`` 覆盖 ``GraphState`` 声明的全部键。"""
from __future__ import annotations

from typing import Any, TypedDict


class GraphState(TypedDict, total=False):
    # 请求上下文
    history_id: str | None
    file_id_list: list[str] | None
    user_id: str | None
    create_time: str | None
    session_id: str | None
    cached_phone: str
    region_num: str | None
    include_999: bool
    just_get_similar_qa: bool
    access_key: str

    # 问题与抽取结果
    current_node: str
    original_question: str
    additional_info: str | None
    cleaned_question: str
    minimal_question: str
    extracted_info: dict[str, Any]

    # 检索与匹配
    retrieved_qa: list[dict[str, Any]]
    candidate_qa: list[dict[str, Any]]
    matched_qa: list[dict[str, Any]]
    last_matched_qa: list[dict[str, Any]]

    # 分支控制
    needs_redirection: bool
    redirection_uri: str | None
    needs_info_query: bool
    zc_query_parameter: dict[str, Any]
    nk_query_parameter: dict[str, Any]
    after_info_query: bool
    is_multi_api: bool

    # 输出与观测
    final_answer: str | None
    attachment_exists: bool
    show_attachment: bool
    error: str | None
    node_durations: dict[str, float]
    total_duration: float


def initial_state(
    *,
    question: str,
    just_get_similar_qa: bool = False,
    history_id: str | None = None,
    file_id_list: list[str] | None = None,
    user_id: str | None = None,
    create_time: str | None = None,
    session_id: str | None = None,
    attachment: str | None = None,
    region_num: str | None = None,
    include_999: bool = True,
) -> GraphState:
    """构造一次请求完整、无缺键的初始状态。"""
    return GraphState(
        history_id=history_id,
        file_id_list=file_id_list,
        user_id=user_id,
        create_time=create_time,
        session_id=session_id,
        cached_phone="",
        region_num=region_num,
        include_999=include_999,
        just_get_similar_qa=just_get_similar_qa,
        access_key="",
        current_node="",
        original_question=question,
        additional_info=attachment,
        cleaned_question="",
        minimal_question="",
        extracted_info={},
        retrieved_qa=[],
        candidate_qa=[],
        matched_qa=[],
        last_matched_qa=[],
        needs_redirection=False,
        redirection_uri=None,
        needs_info_query=False,
        zc_query_parameter={},
        nk_query_parameter={},
        after_info_query=False,
        is_multi_api=False,
        final_answer=None,
        attachment_exists=False,
        show_attachment=False,
        error=None,
        node_durations={},
        total_duration=0.0,
    )


def has_final_answer(state: GraphState) -> bool:
    """全图统一的「是否已有终态答案」判定。

    历史上路由里 ``is not None`` 与 truthy 混用，让 ``final_answer`` 形成
    None / "" / 文本三态："" 在部分节点表示「继续流程」，在另一些节点却又被
    当作「已有答案、直接进答案生成」。同时 answer_generation 用的是 truthy 判断，
    口径并不一致。这里把 None / "" / 纯空白统一收敛为「无答案」。
    """
    answer = state.get("final_answer")
    return bool(answer and str(answer).strip())


def final_answer_text(state: GraphState) -> str | None:
    """归一化取出答案文本；无答案时返回 None。"""
    return str(state["final_answer"]) if has_final_answer(state) else None
