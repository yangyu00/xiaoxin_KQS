from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import get_similar_qa_service
from typing import Dict, Any


@tracked_node(
    node_name="get_similar_qa_node",
    description="正在运行<获取相似QA>节点",
    output_keys_to_emit=["error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def get_similar_qa(state: GraphState) -> Dict[str, Any]:
    try:
        await get_similar_qa_service.get_similar_qa(
            retrieved_qa=state["retrieved_qa"],
            candidate_qa=state["candidate_qa"]
        )
        return {
            "error": ""
        }
    except Exception as e:
        return {
            "error": f"获取相似QA: {str(e)}"
        }
