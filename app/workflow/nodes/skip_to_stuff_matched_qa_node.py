from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import stuff_matched_qa_service
from typing import Dict, Any


@tracked_node(
    node_name="skip_to_stuff_matched_qa_node",
    description="正在运行<填充匹配qa>节点",
    output_keys_to_emit=["matched_qa", "needs_info_query", "needs_redirection",
                         "redirection_uri", "final_answer", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def stuff_matched_qa(state: GraphState) -> Dict[str, Any]:
    try:
        result = await stuff_matched_qa_service.stuff_matched_qa(
            retrieved_qa=state["retrieved_qa"],
            candidate_qa=state["candidate_qa"],
            last_matched_qa=state["last_matched_qa"],
            history_id=state["history_id"],
        )
        return result
    except Exception as e:
        return {
            "error": f"填充匹配qa: {str(e)}",
            "needs_info_query": False,
            "needs_redirection": False,
            "final_answer": "快捷询问出现问题，您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。"
        }