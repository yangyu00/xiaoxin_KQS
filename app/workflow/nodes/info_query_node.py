from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import info_query_service
from typing import Dict, Any


@tracked_node(
    node_name="info_query",
    description="正在运行<Info查询>节点",
    output_keys_to_emit=["matched_qa", "zc_query_parameter", "nk_query_parameter",
                         "cached_phone", "after_info_query",
                         "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def info_query(state: GraphState) -> Dict[str, Any]:
    original_question = state.get("original_question")
    extracted_info = state.get("extracted_info")
    retrieved_qa = state.get("retrieved_qa") or []
    matched_qa = state.get("matched_qa")
    region_num = state.get("region_num")
    user_id = state.get("user_id")
    session_id = state.get("session_id")
    create_time = state.get("create_time")
    try:
        updated, zc_query_parameter, nk_query_parameter, cached_phone = await info_query_service.enrich_qa_with_info(
            original_question=original_question,
            qa_list=matched_qa,
            index_key="matched_index",
            retrieved_qa=retrieved_qa,
            extracted_info=extracted_info,
            region_num=region_num,
            user_id=user_id,
            session_id=session_id,
            create_time=create_time
        )
        return {"matched_qa": updated,
                "zc_query_parameter": zc_query_parameter,
                "nk_query_parameter": nk_query_parameter,
                "cached_phone": cached_phone,
                "after_info_query": True,
                "error": None}

    except Exception as e:
        from loguru import logger
        logger.exception("UserInfo 查询节点异常")
        return {
            "error": f"UserInfo查询失败: {str(e)}",
            "matched_qa": matched_qa,
            "after_info_query": True
        }
