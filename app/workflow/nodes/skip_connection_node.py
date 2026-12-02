from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import skip_connection_service
from typing import Dict


@tracked_node(
    node_name="skip_connection_node",
    description="",
    output_keys_to_emit=["final_answer", "last_matched_qa", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def skip_connection(state: GraphState) -> Dict:
    try:
        history_id = state["history_id"]
        if not history_id:
            return {}

        updates = await skip_connection_service.handle_historical_state(history_id=history_id)
        return updates

    except Exception as e:
        return {
            "final_answer": "快捷询问出现问题，您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": str(e)
        }
