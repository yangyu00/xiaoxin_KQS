from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import rule_match_service
from typing import Dict


@tracked_node(
    node_name="is_spec_answer",
    description="",
    output_keys_to_emit=["final_answer", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def is_spec_answer(state: GraphState) -> Dict:
    try:
        _is_spec_answer = await rule_match_service.is_spec_answer(user_query=state["original_question"])

        if _is_spec_answer:
            return {
                "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助！！！",
                "error": ""
            }
        else:
            return {"final_answer": "", "error": ""}

    except Exception as e:
        return {
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助！！！",
            "error": str(e)
        }
