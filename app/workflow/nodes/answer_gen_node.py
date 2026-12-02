from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import answer_gen_service
from typing import Dict


@tracked_node(
    node_name="answer_generation",
    description="正在运行<答案生成>节点",
    output_keys_to_emit=["access_key", "final_answer", "attachment_exists", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def answer_generation(state: GraphState) -> Dict:
    try:
        final_answer, access_key, attachment_exists = await answer_gen_service.generate_answer(
            original_question=state["original_question"],
            additional_info=state["additional_info"],
            matched_qa_list=state.get("matched_qa", []),
            retrieved_qa_list=state.get("retrieved_qa", []),
            final_answer=state["final_answer"],
            cached_phone=state["cached_phone"],
        )

        return {"final_answer": final_answer, "access_key": access_key, "attachment_exists": attachment_exists}

    except Exception as e:
        return {
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": str(e)
        }
