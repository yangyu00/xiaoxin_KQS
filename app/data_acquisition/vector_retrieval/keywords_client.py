"""关键词 / 知识 ID 查询：向量检索中间件的补充数据源。

生产路径由 RetrievedAddService 注入共享 httpx 连接池；未注入时保留
aiohttp 兼容路径（独立脚本 / 既有契约测试）。失败与空结果原因统一交调用方
输出过程日志，不再在本层打业务日志。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import aiohttp
import httpx
from loguru import logger

from app.infrastructure.http import TimeoutPolicies

# 仅用于独立调用 / 契约测试的本地占位值；生产地址由 AppContext 注入。
DEFAULT_KEYWORDS_URL = "http://localhost:8005"
DEFAULT_KNOWLEDGE_IDS_URL = "http://localhost:8005"

# 关键词表 / 知识ID映射是低频变动数据；只缓存「成功且非空」的结果，
# 避免把上游一次故障缓存成一整个 TTL 的空表。
CACHE_TTL_SECONDS = 300.0
CACHE_MAX_ENTRIES = 256
_keywords_cache: tuple[float, list[str], str] | None = None
_ids_cache: dict[str, tuple[float, list[str]]] = {}
_cache_lock = asyncio.Lock()


def clear_cache() -> None:
    """显式清空缓存（测试 / 运营刷新）。"""
    global _keywords_cache
    _keywords_cache = None
    _ids_cache.clear()


def _note(reasons: list[str] | None, msg: str, keyword: str | None = None) -> None:
    """把召回链路上的失败 / 空结果原因交给调用方统一输出过程日志。"""
    if reasons is not None:
        reasons.append(f"关键词召回：{msg}")


async def _fetch_status_data(
    url: str,
    params: dict[str, Any] | None,
    client: httpx.AsyncClient | None,
) -> tuple[int, Any]:
    """返回 (HTTP status, 解析后的 JSON)，屏蔽 httpx / aiohttp 两种传输层差异。"""
    if client is not None:
        response = await client.get(
            url, params=params, timeout=TimeoutPolicies.KEYWORDS.timeout()
        )
        return response.status_code, response.json()

    # 兼容路径：无注入时按原有 aiohttp 会话语义执行（保持可被 patch 的契约）
    session = aiohttp.ClientSession()
    try:
        async with session.get(url, params=params) as response:
            return response.status, await response.json()
    finally:
        await session.close()


async def get_keywords(
    client: httpx.AsyncClient | None = None,
    *,
    url: str = DEFAULT_KEYWORDS_URL,
    reasons: list[str] | None = None,
) -> list[str]:
    global _keywords_cache
    cached = _keywords_cache
    if cached and cached[0] > time.monotonic() and cached[2] == url:
        return cached[1]

    try:
        status, data = await _fetch_status_data(url, None, client)
        if status == 200:
            result_value = data.get("result", []) if isinstance(data, dict) else []
            if result_value is not None:
                values = result_value if isinstance(result_value, list) else []
                if not values:
                    _note(reasons, "关键词表接口返回空列表，未补充候选")
                else:
                    async with _cache_lock:
                        _keywords_cache = (
                            time.monotonic() + CACHE_TTL_SECONDS, list(values), url
                        )
                return values
            logger.warning("keywords 返回成功但 result 为空: {}", data)
            _note(reasons, "关键词表接口 result 为空，未补充候选")
            return []
        logger.error("API 请求失败，状态码: {}", status)
        _note(reasons, f"获取关键词表 HTTP 非200（status={status}），未补充候选")
        return []
    except Exception as exc:  # noqa: BLE001 - 召回补回是可选增强，失败只降级
        logger.error("请求发生异常: {}", exc)
        _note(reasons, f"获取关键词表异常（{type(exc).__name__}: {exc}），未补充候选")
        return []


async def get_ids(
    keyword: str,
    client: httpx.AsyncClient | None = None,
    *,
    url: str = DEFAULT_KNOWLEDGE_IDS_URL,
    reasons: list[str] | None = None,
) -> list[str]:
    """按 keyword 从知识 ID 接口获取 result 字段。"""
    cache_key = f"{url}|{keyword}"
    cached = _ids_cache.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1]

    try:
        status, data = await _fetch_status_data(
            url,
            {"keyword": keyword},
            client,
        )
        if status != 200:
            logger.error("API 请求失败，状态码: {}", status)
            _note(
                reasons,
                f"关键词「{keyword}」查知识ID HTTP 非200"
                f"（status={status}），未补充候选",
            )
            return []
        result_value = data.get("result", {}) if isinstance(data, dict) else {}
        if result_value is None:
            logger.warning("knowledge_ids_by_keyword 返回成功但 result 为空: {}", data)
            _note(reasons, f"关键词「{keyword}」查知识ID result 为空，未补充候选")
            return []
        if not isinstance(result_value, list):
            logger.warning(
                "knowledge_ids_by_keyword 返回非列表结构: {}",
                type(result_value).__name__,
            )
            _note(
                reasons,
                f"关键词「{keyword}」查知识ID返回非列表"
                f"（{type(result_value).__name__}），已忽略",
            )
            return []
        if not result_value:
            _note(reasons, f"关键词「{keyword}」未查到知识ID")
        else:
            async with _cache_lock:
                if len(_ids_cache) >= CACHE_MAX_ENTRIES:
                    _ids_cache.pop(next(iter(_ids_cache)))
                _ids_cache[cache_key] = (
                    time.monotonic() + CACHE_TTL_SECONDS, list(result_value)
                )
        return result_value
    except Exception as exc:  # noqa: BLE001
        logger.error("请求发生异常: {}", exc)
        _note(
            reasons,
            f"关键词「{keyword}」查知识ID异常（{type(exc).__name__}: {exc}），未补充候选",
        )
        return []
