"""按 optionKey 查询接口编码的扩展说明（用于日志与前端展示）。

原位于 ``app/infrastructure/api_code_extend.py``，实现已迁至本模块；旧路径保留兼容转发。"""
import aiohttp
from loguru import logger
from typing import Optional
from app.core.settings import settings


async def get_api_code_extend(
        option_key: str,
        session: Optional[aiohttp.ClientSession] = None
) -> Optional[str]:
    """
    异步获取指定 optionKey 对应的 result 值。

    Args:
        option_key (str): 查询键，例如 '接口-YESY_ZJYEBD'。
        session (Optional[aiohttp.ClientSession]): 可选的 aiohttp 会话对象。
            若未提供，函数将自动创建临时会话。

    Returns:
        Optional[str]: 成功时返回 result 字段的字符串值；失败、无数据或非 200 返回空字符串（不返回 None）。
    """
    params = {"optionKey": option_key}

    # 如果外部没有传入 session，则创建一个临时的
    should_close_session = False
    if session is None:
        session = aiohttp.ClientSession()
        should_close_session = True

    try:
        async with session.get(settings.API_CODE_EXTEND_URL, params=params) as response:
            # 检查 HTTP 状态码是否为 200
            if response.status == 200:
                data = await response.json()

                # 尝试从 JSON 中提取 'result' 字段
                # 使用 .get() 防止 key 不存在时报错
                result_value = data.get("result")

                if result_value is not None:
                    return str(result_value)
                else:
                    logger.warning(f"api_code_extend 返回成功但 result 为空: {data}")
                    return ""
            else:
                logger.error(f"API 请求失败，状态码: {response.status}")
                return ""

    except Exception as e:
        logger.error(f"请求发生异常: {e}")
        return ""

    finally:
        # 如果是内部创建的 session，用完记得关闭
        if should_close_session:
            await session.close()
