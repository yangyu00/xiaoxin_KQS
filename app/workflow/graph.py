from langgraph.graph import StateGraph, END
from loguru import logger

from app.workflow.state import GraphState

# 导入节点函数
from app.workflow.nodes.skip_connection_node import skip_connection
from app.workflow.nodes.skip_to_stuff_matched_qa_node import stuff_matched_qa
from app.workflow.nodes.is_spec_answer_node import is_spec_answer
from app.workflow.nodes.attachment_data_extract_node import attachment_data_extract
from app.workflow.nodes.preprocess_query_node import preprocess_query
from app.workflow.nodes.rag_query_node import rag_query
from app.workflow.nodes.candidate_select_node import candidate_select
from app.workflow.nodes.get_similar_qa_node import get_similar_qa
from app.workflow.nodes.qa_match_node import qa_match
from app.workflow.nodes.info_query_node import info_query
from app.workflow.nodes.redirection_node import redirection
from app.workflow.nodes.answer_gen_node import answer_generation
from app.workflow.nodes.attachment_judge_node import attachment_judge
from app.workflow.nodes.troubleshoot_node import troubleshoot
from app.workflow.nodes.multiAPI_node import multi_api


def create_workflow():
    """创建 LangGraph 工作流"""
    workflow = StateGraph(GraphState)

    # 添加节点
    workflow.add_node("skip_connection", skip_connection)
    workflow.add_node("stuff_matched_qa", stuff_matched_qa)
    workflow.add_node("is_spec_answer", is_spec_answer)
    workflow.add_node("attachment_data_extract", attachment_data_extract)
    workflow.add_node("preprocess_query", preprocess_query)
    workflow.add_node("rag_query", rag_query)
    workflow.add_node("candidate_select", candidate_select)
    workflow.add_node("get_similar_qa", get_similar_qa)
    workflow.add_node("qa_match", qa_match)
    workflow.add_node("info_query", info_query)
    workflow.add_node("redirection", redirection)
    workflow.add_node("answer_generation", answer_generation)
    workflow.add_node("attachment_judge", attachment_judge)
    workflow.add_node("troubleshoot", troubleshoot)
    workflow.add_node("multi_api", multi_api)

    # 设置入口点
    workflow.set_entry_point("skip_connection")

    def route_after_skip_connection(state: GraphState) -> str:
        """
        根据 state 决定 skip_connection 之后的下一个节点。
        """
        if state.get("final_answer"):
            return "answer_generation"

        if state.get("history_id"):
            return "stuff_matched_qa"

        return "is_spec_answer"

    workflow.add_conditional_edges(
        "skip_connection",
        route_after_skip_connection,
        {
            "is_spec_answer": "is_spec_answer",
            "stuff_matched_qa": "stuff_matched_qa",
            "answer_generation": "answer_generation"
        }
    )

    def route_after_stuff_matched_qa(state: GraphState) -> str:
        """
        根据 state 决定 stuff_matched_qa 之后的下一个节点。
        """
        if state.get("final_answer") is not None:
            return "answer_generation"

        if state.get("needs_redirection") is True:
            return "redirection"

        logger.info(state.get("matched_qa"))
        if state.get("matched_qa") and len(state["matched_qa"]) > 0:
            if state.get("matched_qa")[0]["matched_index"] > 900:
                return "troubleshoot"

            if state.get("is_multi_api"):
                if state.get("after_info_query"):
                    return "multi_api"
                else:
                    return "info_query"

            if state.get("needs_info_query") is True:
                return "info_query"

        return "answer_generation"

    workflow.add_conditional_edges(
        "stuff_matched_qa",
        route_after_stuff_matched_qa,
        {
            "redirection": "redirection",
            "info_query": "info_query",
            "troubleshoot": "troubleshoot",
            "multi_api": "multi_api",
            "answer_generation": "answer_generation"
        }
    )

    def route_after_is_spec_answer(state: GraphState) -> str:
        """
        根据 state 决定 is_spec_answer 之后的下一个节点。
        """
        if state.get("final_answer"):
            return "answer_generation"

        return "attachment_data_extract"

    workflow.add_conditional_edges(
        "is_spec_answer",
        route_after_is_spec_answer,
        {
            "attachment_data_extract": "attachment_data_extract",
            "answer_generation": "answer_generation"
        }
    )

    def route_after_attachment_data_extract(state: GraphState) -> str:
        """
        根据 state 决定 attachment_data_extract 之后的下一个节点。
        """
        if state.get("final_answer"):
            return "answer_generation"

        return "preprocess_query"

    workflow.add_conditional_edges(
        "attachment_data_extract",
        route_after_attachment_data_extract,
        {
            "preprocess_query": "preprocess_query",
            "answer_generation": "answer_generation"
        }
    )

    # 添加普通边
    workflow.add_edge("preprocess_query", "rag_query")

    def route_after_rag_query(state: GraphState) -> str:
        """
        根据 state 决定 rag_query 之后的下一个节点。
        """
        if state.get("final_answer") is not None:
            return "answer_generation"

        return "candidate_select"

    workflow.add_conditional_edges(
        "rag_query",
        route_after_rag_query,
        {
            "candidate_select": "candidate_select",
            "answer_generation": "answer_generation"
        }
    )

    def route_after_candidate_select(state: GraphState) -> str:
        """
        根据 state 决定 candidate_select 之后的下一个节点。 
        """
        if state.get("just_get_similar_qa"):
            return "get_similar_qa"

        if state.get("final_answer") is not None:
            return "answer_generation"

        if state.get("candidate_qa"):
            return "qa_match"

        return "troubleshoot"

    workflow.add_conditional_edges(
        "candidate_select",
        route_after_candidate_select,
        {
            "qa_match": "qa_match",
            "answer_generation": "answer_generation",
            "get_similar_qa": "get_similar_qa",
            "troubleshoot": "troubleshoot"
        }
    )

    def route_after_qa_match(state: GraphState) -> str:
        """
        根据 state 决定 qa_match 之后的下一个节点。
        """
        if state.get("final_answer") is not None:
            return "answer_generation"

        if state.get("needs_redirection") is True:
            return "redirection"

        logger.info(state.get("matched_qa"))
        if state.get("matched_qa") and len(state["matched_qa"]) > 0:
            if state.get("matched_qa")[0]["matched_index"] > 900:
                return "troubleshoot"

            if state.get("is_multi_api"):
                if state.get("after_info_query"):
                    return "multi_api"
                else:
                    return "info_query"

            if state.get("needs_info_query") is True:
                return "info_query"

        return "answer_generation"

    workflow.add_conditional_edges(
        "qa_match",
        route_after_qa_match,
        {
            "redirection": "redirection",
            "info_query": "info_query",
            "troubleshoot": "troubleshoot",
            "multi_api": "multi_api",
            "answer_generation": "answer_generation"
        }
    )

    def route_after_info_query(state: GraphState) -> str:
        """
        根据 state 决定 info_query 之后的下一个节点。
        """
        if state.get("is_multi_api") is True:
            return "multi_api"

        return "answer_generation"

    workflow.add_conditional_edges(
        "info_query",
        route_after_info_query,
        {
            "multi_api": "multi_api",
            "answer_generation": "answer_generation"
        }
    )

    def route_after_multi_api(state: GraphState) -> str:
        """
        根据 state 决定 multi_api 之后的下一个节点。
        """
        if state.get("needs_redirection") is True:
            return "redirection"

        return END

    workflow.add_conditional_edges(
        "multi_api",
        route_after_multi_api,
        {
            "redirection": "redirection",
            END: END
        }
    )

    workflow.add_edge("answer_generation", "attachment_judge")
    workflow.add_edge("get_similar_qa", END)
    workflow.add_edge("redirection", END)
    workflow.add_edge("attachment_judge", END)
    workflow.add_edge("troubleshoot", END)

    return workflow.compile()


# 全局工作流实例
compiled_workflow = create_workflow()
