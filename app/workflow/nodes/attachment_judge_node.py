from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import attachment_judge_service
from typing import Dict
from langgraph.config import get_stream_writer


@tracked_node(
    node_name="attachment_judge",
    description="",
    output_keys_to_emit=["show_attachment", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def attachment_judge(state: GraphState) -> Dict:
    try:
        show_attachment = await attachment_judge_service.attachment_judge(
            attachment_exists=state["attachment_exists"],
            final_answer=state["final_answer"],
        )

        writer = get_stream_writer()
        event = {
            "type": "attachment_judge",
            "access_key": state["access_key"],
            "show_attachment": show_attachment,
        }
        writer(event)

        return {"show_attachment": show_attachment}

    except Exception as e:
        return {
            "show_attachment": False,
            "error": str(e)
        }
