import re
from typing import Dict

from loguru import logger

from app.core.config import config
from app.core.dependencies import preprocess_service
from app.utils.redis_client import redis_client
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState


def is_valid_phone(phone: str) -> bool:
    """校验是否为合规的11位中国大陆手机号"""
    pattern = re.compile(r"^1[3-9]\d{9}$")
    return bool(pattern.match(phone))


def extract_first_phone(text: str) -> str | None:
    """提取文本中第一次出现的11位手机号，没找到返回 None"""
    match = re.search(r"1[3-9]\d{9}", text)
    return match.group() if match else ""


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
        result = await preprocess_service.get_prodid(state["original_question"], state["additional_info"])

        extracted_info["errinfo"] = err_info
        extracted_info["inv_id"] = inv_id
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

        # 3. 如果提取到了手机号且存在 session_id，更新 Redis 映射
        session_id = state.get("session_id")
        phone_list = extracted_info.get("phone", [])

        cached_phone = extract_first_phone(original_question)

        if session_id and phone_list:
            for one_phone in phone_list:
                if is_valid_phone(one_phone):
                    cached_phone = one_phone
                    break

            if cached_phone:
                await redis_client.set(session_id, cached_phone)
                logger.info(f"已更新 Redis 映射：session_id={session_id}, phone={cached_phone}")

        else:
            extracted_info["phone"] = []
            phone_list = []

            # 4. 如果未提取到手机号，但存在 session_id，尝试从 Redis 获取 cached_phone
        if session_id and not phone_list:
            try:
                cached_phone = await redis_client.get(session_id)
                if cached_phone:
                    logger.info(f"本轮未提取到手机号，从 Redis 命中 session_id={session_id} 的手机号: {cached_phone}")
                    # 将获取到的手机号填回 extracted_info
                    extracted_info["phone"] = [cached_phone]
                else:
                    logger.warning(f"本轮未提取到手机号，且 Redis 中未找到 session_id={session_id} 的映射")
            except Exception as e:
                logger.error(f"从 Redis 获取 session_id={session_id} 的手机号失败: {str(e)}")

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
