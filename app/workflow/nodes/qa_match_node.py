from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import qa_matching_service
from typing import Dict, Any


@tracked_node(
    node_name="qa_match",
    description="正在运行<尝试匹配最终QA>节点",
    output_keys_to_emit=["matched_qa", "needs_info_query", "needs_redirection",
                         "redirection_uri", "final_answer", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def qa_match(state: GraphState) -> Dict[str, Any]:
    try:
        result = await qa_matching_service.match_qa(
            original_question=state["original_question"],
            cleaned_question=state["cleaned_question"],
            minimal_question=state["minimal_question"],
            retrieved_qa=state["retrieved_qa"],
            candidate_qa=state["candidate_qa"]
        )
        return result
    except Exception as e:
        return {
            "error": f"QA匹配失败: {str(e)}",
            "needs_info_query": False,
            "needs_redirection": False,
            "final_answer": "对不起，未在数据库中找到相似内容，无法回答您的问题，抱歉"
        }