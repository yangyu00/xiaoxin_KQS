"""节点注册表：图里有哪些节点、发什么事件、失败时回退什么，一张表说清楚。"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from app.core.messages import (
    ATTACHMENT_FAILED,
    HISTORY_FAILED,
    NO_MATCH,
    OUT_OF_SCOPE,
)
from app.domain.names import NodeName
from app.workflow import handlers
from app.workflow.tracking import NodeSpec, make_node

if TYPE_CHECKING:
    from app.bootstrap import AppContext

NODE_SPECS: tuple[NodeSpec, ...] = (
    NodeSpec(
        name=NodeName.SKIP_CONNECTION,
        handler=handlers.skip_connection,
        description="",
        emit=("final_answer", "last_matched_qa", "error"),
        on_error={"final_answer": HISTORY_FAILED},
    ),
    NodeSpec(
        name=NodeName.STUFF_MATCHED_QA,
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
        name=NodeName.IS_SPEC_ANSWER,
        handler=handlers.is_spec_answer,
        description="",
        emit=("final_answer", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name=NodeName.ATTACHMENT_DATA_EXTRACT,
        handler=handlers.attachment_data_extract,
        description="正在运行<附件内容提取>节点",
        emit=("final_answer", "additional_info", "error"),
        on_error={"final_answer": ATTACHMENT_FAILED},
    ),
    NodeSpec(
        name=NodeName.PREPROCESS_QUERY,
        handler=handlers.preprocess_query,
        description="正在运行<问题预处理>节点",
        emit=(
            "original_question", "cleaned_question", "minimal_question",
            "extracted_info", "cached_phone", "error",
        ),
        error_prefix="预处理失败",
    ),
    NodeSpec(
        name=NodeName.RAG_QUERY,
        handler=handlers.rag_query,
        description="正在运行<RAG查询>节点",
        emit=("retrieved_qa", "final_answer", "error"),
        error_prefix="RAG查询失败",
        on_error={"retrieved_qa": [], "final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name=NodeName.CANDIDATE_SELECT,
        handler=handlers.candidate_select,
        description="正在运行<初步拣选候选QA>节点",
        emit=("candidate_qa", "final_answer", "error"),
        error_prefix="候选选择失败",
        on_error={"candidate_qa": [], "final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name=NodeName.GET_SIMILAR_QA,
        handler=handlers.get_similar_qa,
        description="正在运行<获取相似QA>节点",
        emit=("error",),
        error_prefix="获取相似QA",
    ),
    NodeSpec(
        name=NodeName.QA_MATCH,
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
        name=NodeName.INFO_QUERY,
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
        name=NodeName.REDIRECTION,
        handler=handlers.redirection,
        description="正在运行<重定向>节点",
        emit=("access_key", "cached_phone", "error"),
        # 原本的 on_error={"final_answer": OUT_OF_SCOPE} 是死配置：本节点后直接 END
        # （见 routing.STATIC_EDGES），且 final_answer 不在 emit 白名单内，兜底文本
        # 既不进 SSE 也无下游节点消费。删除后由 make_node 统一记 error 字段。
        on_error={},
    ),
    NodeSpec(
        name=NodeName.ANSWER_GENERATION,
        handler=handlers.answer_generation,
        description="正在运行<答案生成>节点",
        emit=("access_key", "final_answer", "attachment_exists", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
    NodeSpec(
        name=NodeName.ATTACHMENT_JUDGE,
        handler=handlers.attachment_judge,
        description="",
        emit=("show_attachment", "error"),
        on_error={"show_attachment": False},
    ),
    NodeSpec(
        name=NodeName.MULTI_API,
        handler=handlers.multi_api,
        description="正在运行<多接口>节点",
        emit=("final_answer", "needs_redirection", "redirection_uri", "error"),
        on_error={"final_answer": OUT_OF_SCOPE},
    ),
)


def build_nodes(ctx: AppContext) -> dict[str, Callable]:
    return {spec.name: make_node(spec, ctx) for spec in NODE_SPECS}
