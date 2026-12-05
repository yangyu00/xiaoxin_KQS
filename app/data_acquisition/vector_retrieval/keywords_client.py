"""关键词 / 知识 ID 查询：向量检索中间件的补充数据源。

原位于 ``app/infrastructure/keywords.py``，实现已迁至本模块；旧路径保留兼容转发。"""
from typing import List, Optional

import aiohttp
from loguru import logger

from app.core.settings import settings


async def get_keywords(session: Optional[aiohttp.ClientSession] = None) -> List[str]:
    should_close_session = False
    if session is None:
        session = aiohttp.ClientSession()
        should_close_session = True

    try:
        async with session.get(settings.KEYWORDS_URL) as response:
            # 检查 HTTP 状态码是否为 200
            if response.status == 200:
                data = await response.json()

                # 尝试从 JSON 中提取 'result' 字段
                result_value = data.get("result", [])

                if result_value is not None:
                    return result_value
                else:
                    logger.warning(f"keywords 返回成功但 result 为空: {data}")
                    return []
            else:
                logger.error(f"API 请求失败，状态码: {response.status}")
                return []

    except Exception as e:
        logger.error(f"请求发生异常: {e}")
        return []

    finally:
        # 如果是内部创建的 session，用完记得关闭
        if should_close_session:
            await session.close()


async def get_ids(
        keyword: str,
        session: Optional[aiohttp.ClientSession] = None
) -> List[str]:
    """
    按 keyword 从 KNOWLEDGE_IDS_BY_KEYWORD_URL 获取 result 字段。

    Args:
        keyword (str): 查询键。
        session (Optional[aiohttp.ClientSession]): 可选的 aiohttp 会话对象。
            若未提供，函数将自动创建临时会话。

    Returns:
        List[str]: 成功返回 result 字段的列表；失败返回 []。
    """
    params = {"keyword": keyword}

    should_close_session = False
    if session is None:
        session = aiohttp.ClientSession()
        should_close_session = True

    try:
        async with session.get(settings.KNOWLEDGE_IDS_BY_KEYWORD_URL, params=params) as response:
            # 检查 HTTP 状态码是否为 200
            if response.status == 200:
                data = await response.json()

                # 尝试从 JSON 中提取 'result' 字段
                # 使用 .get() 防止 key 不存在时报错
                result_value = data.get("result", {})

                if result_value is not None:
                    return result_value
                else:
                    logger.warning(f"knowledge_ids_by_keyword 返回成功但 result 为空: {data}")
                    return []
            else:
                logger.error(f"API 请求失败，状态码: {response.status}")
                return []

    except Exception as e:
        logger.error(f"请求发生异常: {e}")
        return []

    finally:
        # 如果是内部创建的 session，用完记得关闭
        if should_close_session:
            await session.close()
