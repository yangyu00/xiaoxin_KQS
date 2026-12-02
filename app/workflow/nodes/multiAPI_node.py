from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import multi_api_service
from typing import Dict


@tracked_node(
    node_name="multi_api",
    description="正在运行<多接口>节点",
    output_keys_to_emit=["final_answer", "needs_redirection", "redirection_uri", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def multi_api(state: GraphState) -> Dict:
    try:
        original_question = state["original_question"]
        additional_info = state["additional_info"]
        zc_query_parameter = state["zc_query_parameter"]
        nk_query_parameter = state["nk_query_parameter"]

        final_answer, needs_redirection, redirection_uri = await multi_api_service.generate_answer(
            session_id=state["session_id"],
            original_question=original_question,
            additional_info=additional_info,
            matched_qa_list=state.get("matched_qa", []),
            region_num=state["region_num"],
            zc_query_parameter=zc_query_parameter,
            nk_query_parameter=nk_query_parameter,
            cached_phone=state["cached_phone"]
        )

        return {"final_answer": final_answer, "needs_redirection": needs_redirection, "redirection_uri": redirection_uri}

    except Exception as e:
        return {
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": str(e)
        }
