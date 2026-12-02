from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import redirection_service
from typing import Dict


@tracked_node(
    node_name="redirection",
    description="正在运行<重定向>节点",
    output_keys_to_emit=["access_key", "cached_phone", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def redirection(state: GraphState) -> Dict:
    try:
        cached_phone = state.get("cached_phone", "")
        cached_phone = "无缓存电话" if not cached_phone else cached_phone
        access_key = await redirection_service.redirection(
            redirection_uri=state.get("redirection_uri", ""),
            matched_qa_list=state.get("matched_qa", []),
            session_id=state.get("session_id", ""),
            cached_phone=cached_phone,
        )
        return {"access_key": access_key, "cached_phone": cached_phone}

    except Exception as e:
        return {
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": str(e)
        }
