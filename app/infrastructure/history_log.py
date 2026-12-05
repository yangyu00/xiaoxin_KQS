import aiohttp
from loguru import logger
from typing import Optional
from app.core.settings import settings


async def get_history_log(
        talkId: str,
        session: Optional[aiohttp.ClientSession] = None
) -> Optional[str]:
    """
    按 talkId 从 HISTORY_LOG_URL 获取历史日志：取响应 result.logs。

    Args:
        talkId (str): 会话 ID。
        session (Optional[aiohttp.ClientSession]): 可选的 aiohttp 会话对象。
            若未提供，函数将自动创建临时会话。

    Returns:
        Optional[str]: 成功时返回 result.logs；失败、无数据或非 200 返回空字符串（不返回 None）。
    """
    params = {"talkId": talkId}

    should_close_session = False
    if session is None:
        session = aiohttp.ClientSession()
        should_close_session = True

    try:
        async with session.get(settings.HISTORY_LOG_URL, params=params) as response:
            if response.status == 200:
                data = await response.json()

                result_value = data.get("result", {}).get("logs")

                if result_value is not None:
                    return result_value
                else:
                    logger.warning(f"history_log 返回成功但 result 为空: {data}")
                    return ""
            else:
                logger.error(f"API 请求失败，状态码: {response.status}")
                return ""

    except Exception as e:
        logger.error(f"请求发生异常: {e}")
        return ""

    finally:
        if should_close_session:
            await session.close()

