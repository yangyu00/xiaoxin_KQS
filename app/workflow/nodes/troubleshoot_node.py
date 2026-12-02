from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import troubleshoot_service
from typing import Dict


@tracked_node(
    node_name="troubleshoot",
    description="正在运行<通用排障>节点",
    output_keys_to_emit=["final_answer", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def troubleshoot(state: GraphState) -> Dict:
    try:
        original_question = state["original_question"]
        additional_info = state["additional_info"]
        if additional_info:
            original_question = str(original_question) + "附件内容为：" + str(additional_info)

        final_answer = await troubleshoot_service.generate_answer(
            original_question=original_question,
            matched_qa_list=state.get("matched_qa", []),
            region_num=state["region_num"],
            cached_phone=state["cached_phone"]
        )

        return {"final_answer": final_answer}

    except Exception as e:
        return {
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": str(e)
        }
