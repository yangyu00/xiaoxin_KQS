from typing import Dict

from loguru import logger

from app.core.config import config
from app.core.dependencies import preprocess_service
from app.utils.phone_utils import extract_first_phone, is_valid_phone
from app.utils.redis_client import redis_client
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState


@tracked_node(
    node_name="preprocess_query",
    description="正在运行<问题预处理>节点",
    output_keys_to_emit=["original_question", "cleaned_question", "minimal_question",
                         "extracted_info", "cached_phone",
                         "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def preprocess_query(state: GraphState) -> Dict:
    """预处理节点：清理问题并提取信息"""
    try:
        is_error_attachment = False
        error_message = ""

        # 1. 先处理一遍原始问题 (因为原始问题中可能存在电话号等信息)
        result = await preprocess_service.clean_question(state["original_question"],
                                                         state["additional_info"],
                                                         is_error_attachment)
        original_question = result.get("original_question", "")
        minimal_question = result.get("minimal_question", "")
        cleaned_question = result.get("cleaned_question", "")
        extracted_info = result.get("extracted_info", {})

        err_info = await preprocess_service.extract_err_info(state["original_question"], state["additional_info"])
        inv_id = await preprocess_service.extract_inv_id(state["original_question"], state["additional_info"])
        prodname = await preprocess_service.extract_prodname(state["original_question"], state["additional_info"])
        result = await preprocess_service.get_prodid(state["original_question"], state["additional_info"])

        extracted_info["errinfo"] = err_info
        extracted_info["inv_id"] = inv_id
        extracted_info["prodname"] = prodname
        extracted_info["prodid"] = result["prodid"]

        # 2. 判断附件信息是否为报错信息，若是报错信息，则用附件内容替换原始问题
        if state["additional_info"]:
            result = await preprocess_service.is_error_attachment(state["additional_info"])
            is_error_attachment = result["is_error"]
            error_message = result["error_message"]
            logger.info(f"is_error_attachment: {is_error_attachment} error_message: {error_message}")
        if is_error_attachment:
            result = await preprocess_service.clean_question(error_message,
                                                             state["additional_info"],
                                                             is_error_attachment)
            original_question = result.get("original_question", "")
            minimal_question = result.get("minimal_question", "")
            cleaned_question = result.get("cleaned_question", "")

        # 3. 号码口径统一：模型抽取结果优先，原始问题正则兜底保底；
        #    session_id 只决定"是否读写 Redis 历史映射"，不决定本轮能否使用号码。
        session_id = state.get("session_id")
        phone_list = extracted_info.get("phone", [])
        if not isinstance(phone_list, list):
            phone_list = [phone_list] if phone_list else []

        # 文本兜底先算出来，保证模型漏抽 12 位区号号码时仍可用
        text_phone = extract_first_phone(original_question)
        cached_phone = text_phone

        # 模型结果合法时优先覆盖文本兜底值（不再因 session_id 缺失被清空）
        for one_phone in phone_list:
            if is_valid_phone(one_phone):
                cached_phone = one_phone
                break

        # 4. 本轮文本与模型都没给号码时，才回退 Redis 历史映射（仅 session_id 存在时）
        phone_from_redis = False
        if not cached_phone and session_id:
            try:
                redis_phone = await redis_client.get(session_id)
                if redis_phone and is_valid_phone(str(redis_phone)):
                    cached_phone = str(redis_phone)
                    phone_from_redis = True
                    logger.info(f"本轮未抽到号码，从 Redis 命中 session_id={session_id} 的号码: {cached_phone}")
            except Exception as e:
                logger.error(f"从 Redis 获取 session_id={session_id} 的号码失败: {str(e)}")

        # 5. 无论有没有 session_id，都把最终号码回写到 extracted_info，
        #    供 info_query / 下游节点统一取用；有 session_id、号码非空且不是刚从 Redis 读出时才落 Redis。
        if cached_phone:
            extracted_info["phone"] = [cached_phone]
            if session_id and not phone_from_redis:
                try:
                    await redis_client.set(session_id, cached_phone)
                    logger.info(f"已更新 Redis 映射：session_id={session_id}, phone={cached_phone}")
                except Exception as e:
                    logger.error(f"更新 Redis 映射失败: {str(e)}")
            elif text_phone:
                logger.info(f"本轮从问题文本兜底提取到号码（无 session_id，不写 Redis）: {cached_phone}")
        else:
            extracted_info["phone"] = []
            logger.warning("本轮未提取到号码，且无可用 Redis 历史映射")

        return {
            "original_question": original_question,
            "minimal_question": minimal_question,
            "cleaned_question": cleaned_question,
            "extracted_info": extracted_info,
            "cached_phone": cached_phone
        }
    except Exception as e:
        return {
            "error": f"预处理失败：{str(e)}"
        }
