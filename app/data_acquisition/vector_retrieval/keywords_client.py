"""关键词 / 知识 ID 查询：向量检索中间件的补充数据源。"""
from typing import List, Optional

import aiohttp
from loguru import logger

from app.core.settings import settings


def _note(reasons: Optional[List[str]], msg: str) -> None:
    """把召回链路上的失败 / 空结果原因交给调用方统一输出过程日志。"""
    if reasons is not None:
        reasons.append(f"关键词召回：{msg}")


async def get_keywords(
        session: Optional[aiohttp.ClientSession] = None,
        reasons: Optional[List[str]] = None,
) -> List[str]:
    should_close_session = False
    if session is None:
        session = aiohttp.ClientSession()
        should_close_session = True

    try:
        async with session.get(settings.KEYWORDS_URL) as response:
            if response.status == 200:
                data = await response.json()

                result_value = data.get("result", [])

                if result_value is not None:
                    if not result_value:
                        _note(reasons, "关键词表接口返回空列表，未补充候选")
                    return result_value
                else:
                    logger.warning(f"keywords 返回成功但 result 为空: {data}")
                    _note(reasons, "关键词表接口 result 为空，未补充候选")
                    return []
            else:
                logger.error(f"API 请求失败，状态码: {response.status}")
                _note(reasons, f"获取关键词表 HTTP 非200（status={response.status}），未补充候选")
                return []

    except Exception as e:
        logger.error(f"请求发生异常: {e}")
        _note(reasons, f"获取关键词表异常（{type(e).__name__}: {e}），未补充候选")
        return []

    finally:
        if should_close_session:
            await session.close()


async def get_ids(
        keyword: str,
        session: Optional[aiohttp.ClientSession] = None,
        reasons: Optional[List[str]] = None,
) -> List[str]:
    """
    按 keyword 从 KNOWLEDGE_IDS_BY_KEYWORD_URL 获取 result 字段。

    Args:
        keyword (str): 查询键。
        session (Optional[aiohttp.ClientSession]): 可选的 aiohttp 会话对象。
            若未提供，函数将自动创建临时会话。
        reasons (Optional[List[str]]): 可选的原因收集列表，供调用方输出过程日志。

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
            if response.status == 200:
                data = await response.json()

                result_value = data.get("result", {})

                if result_value is not None:
                    # 下游按 list 直接 extend；非列表结构（如空 dict）不能当 ID 用。
                    if not isinstance(result_value, list):
                        logger.warning(
                            f"knowledge_ids_by_keyword 返回非列表结构: {type(result_value).__name__}"
                        )
                        _note(
                            reasons,
                            f"关键词「{keyword}」查知识ID返回非列表"
                            f"（{type(result_value).__name__}），已忽略",
                        )
                        return []
                    if not result_value:
                        _note(reasons, f"关键词「{keyword}」未查到知识ID")
                    return result_value
                else:
                    logger.warning(f"knowledge_ids_by_keyword 返回成功但 result 为空: {data}")
                    _note(reasons, f"关键词「{keyword}」查知识ID result 为空，未补充候选")
                    return []
            else:
                logger.error(f"API 请求失败，状态码: {response.status}")
                _note(
                    reasons,
                    f"关键词「{keyword}」查知识ID HTTP 非200"
                    f"（status={response.status}），未补充候选",
                )
                return []

    except Exception as e:
        logger.error(f"请求发生异常: {e}")
        _note(
            reasons,
            f"关键词「{keyword}」查知识ID异常（{type(e).__name__}: {e}），未补充候选",
        )
        return []

    finally:
        if should_close_session:
            await session.close()
