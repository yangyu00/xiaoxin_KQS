"""节点注册表：图里有哪些节点、发什么事件、失败时回退什么，一张表说清楚。"""
from __future__ import annotations

from typing import Callable

from app.core.context import AppContext
from app.core.messages import (
    ATTACHMENT_FAILED,
    HISTORY_FAILED,
    NO_MATCH,
    OUT_OF_SCOPE,
)
from app.core.settings import Settings
from app.workflow import handlers
from app.workflow.tracking import NodeSpec, make_node

NODE_SPECS: tuple[NodeSpec, ...] = (
    NodeSpec(
        name="skip_connection",
        handler=handlers.skip_connection,
        description="",
        emit=("final_answer", "last_matched_qa", "error"),
        on_error={"final_answer": HISTORY_FAILED},
    ),
    NodeSpec(
        name="stuff_matched_qa",
        handler=handlers.stuff_matched_qa,
        description="正在运行<填充匹配qa>节点",
        emit=(
            "matched_qa", "needs_info_query", "needs_redirection",
            "redirection_uri", "final_answer", "error",
        ),
        error_prefix="填充匹配qa",
        on_error={
            "needs_info_query": False,
            "needs_redirection": False,
            "final_answer": HISTORY_FAILED,
        },
    ),
    NodeSpec(
        name="is_spec_answer",
        handler=handlers.is_spec_answer,
        description="",
        emit=("final_answer", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name="attachment_data_extract",
        handler=handlers.attachment_data_extract,
        description="正在运行<附件内容提取>节点",
        emit=("final_answer", "additional_info", "error"),
        on_error={"final_answer": ATTACHMENT_FAILED},
    ),
    NodeSpec(
        name="preprocess_query",
        handler=handlers.preprocess_query,
        description="正在运行<问题预处理>节点",
        emit=(
            "original_question", "cleaned_question", "minimal_question",
            "extracted_info", "cached_phone", "error",
        ),
        error_prefix="预处理失败",
    ),
    NodeSpec(
        name="rag_query",
        handler=handlers.rag_query,
        description="正在运行<RAG查询>节点",
        emit=("retrieved_qa", "final_answer", "error"),
        error_prefix="RAG查询失败",
        on_error={"retrieved_qa": [], "final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name="candidate_select",
        handler=handlers.candidate_select,
        description="正在运行<初步拣选候选QA>节点",
        emit=("candidate_qa", "final_answer", "error"),
        error_prefix="候选选择失败",
        on_error={"candidate_qa": [], "final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name="get_similar_qa",
        handler=handlers.get_similar_qa,
        description="正在运行<获取相似QA>节点",
        emit=("error",),
        error_prefix="获取相似QA",
    ),
    NodeSpec(
        name="qa_match",
        handler=handlers.qa_match,
        description="正在运行<尝试匹配最终QA>节点",
        emit=(
            "matched_qa", "needs_info_query", "needs_redirection",
            "redirection_uri", "final_answer", "error",
        ),
        error_prefix="QA匹配失败",
        on_error={
            "needs_info_query": False,
            "needs_redirection": False,
            "final_answer": NO_MATCH,
        },
    ),
    NodeSpec(
        name="info_query",
        handler=handlers.info_query,
        description="正在运行<Info查询>节点",
        emit=(
            "matched_qa", "zc_query_parameter", "nk_query_parameter",
            "cached_phone", "after_info_query", "error",
        ),
        error_prefix="UserInfo查询失败",
        on_error={"after_info_query": True},
    ),
    NodeSpec(
        name="redirection",
        handler=handlers.redirection,
        description="正在运行<重定向>节点",
        emit=("access_key", "cached_phone", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name="answer_generation",
        handler=handlers.answer_generation,
        description="正在运行<答案生成>节点",
        emit=("access_key", "final_answer", "attachment_exists", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name="attachment_judge",
        handler=handlers.attachment_judge,
        description="",
        emit=("show_attachment", "error"),
        on_error={"show_attachment": False},
    ),
    NodeSpec(
        name="troubleshoot",
        handler=handlers.troubleshoot,
        description="正在运行<通用排障>节点",
        emit=("final_answer", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name="multi_api",
        handler=handlers.multi_api,
        description="正在运行<多接口>节点",
        emit=("final_answer", "needs_redirection", "redirection_uri", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
)


def build_nodes(ctx: AppContext, settings: Settings) -> dict[str, Callable]:
    debug = settings.API_OP_MODE != "prod"
    return {spec.name: make_node(spec, ctx, debug=debug) for spec in NODE_SPECS}
