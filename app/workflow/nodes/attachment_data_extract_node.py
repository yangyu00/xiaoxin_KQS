from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import attachment_data_extract_service
from typing import Dict


@tracked_node(
    node_name="attachment_data_extract",
    description="正在运行<附件内容提取>节点",
    output_keys_to_emit=["final_answer", "additional_info", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def attachment_data_extract(state: GraphState) -> Dict:
    file_id_list = state["file_id_list"]
    if not file_id_list:
        return {"final_answer": "", "error": ""}

    try:
        additional_info = await attachment_data_extract_service.attachment_data_extract(file_id_list=file_id_list)
        if additional_info["status"]:
            return {"final_answer": "", "additional_info": additional_info["msg"], "error": ""}
        else:
            return {
                "final_answer": "非常抱歉，附件内容提取失败，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助！",
                "error": ""
            }

    except Exception as e:
        return {
            "final_answer": "非常抱歉，附件内容提取失败，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助！",
            "error": str(e)
        }
