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
    # 取一份副本，避免直接改动 state 中被引用的对象
    extracted_info = dict(state.get("extracted_info") or {})
    # preprocess 的正则兜底号码就存在 state.cached_phone，必须透传给查询服务
    cached_phone = (state.get("cached_phone") or "").strip()
    if cached_phone:
        extracted_info["phone"] = [cached_phone]
    retrieved_qa = state.get("retrieved_qa") or []
    matched_qa = state.get("matched_qa")
    region_num = state.get("region_num")
    user_id = state.get("user_id")
    session_id = state.get("session_id")
    create_time = state.get("create_time")
    try:
        updated, zc_query_parameter, nk_query_parameter, resolved_phone = await info_query_service.enrich_qa_with_info(
            original_question=original_question,
            qa_list=matched_qa,
            index_key="matched_index",
            retrieved_qa=retrieved_qa,
            extracted_info=extracted_info,
            region_num=region_num,
            user_id=user_id,
            session_id=session_id,
            create_time=create_time,
            cached_phone=cached_phone
        )
        if resolved_phone:
            extracted_info["phone"] = [resolved_phone]
        return {"matched_qa": updated,
                "zc_query_parameter": zc_query_parameter,
                "nk_query_parameter": nk_query_parameter,
                "cached_phone": resolved_phone,
                "extracted_info": extracted_info,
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
