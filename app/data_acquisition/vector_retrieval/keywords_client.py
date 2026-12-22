"""关键词 / 知识 ID 查询：向量检索中间件的补充数据源。

生产路径由 RetrievedAddService 注入共享 httpx 连接池；未注入时直接复用同一份
共享连接池，不再为独立调用 / 测试另建传输层。失败与空结果原因统一交调用方
输出过程日志，不再在本层打业务日志。
"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx
from loguru import logger

from app.core.defaults import KEYWORDS_URL as DEFAULT_KEYWORDS_URL
from app.core.defaults import KNOWLEDGE_IDS_BY_KEYWORD_URL as DEFAULT_KNOWLEDGE_IDS_URL
from app.infrastructure.http import TimeoutPolicies, get_shared_client
from app.infrastructure.ttl_cache import (
    DEFAULT_MAX_ENTRIES,
    DEFAULT_TTL_SECONDS,
    MISSING,
    TTLCache,
)

# 独立调用 / 契约测试的占位值来自 app/core/defaults.py；生产地址由 AppContext 注入。

# 关键词表 / 知识ID映射是低频变动数据；只缓存「成功且非空」的结果，
# 避免把上游一次故障缓存成一整个 TTL 的空表。
CACHE_TTL_SECONDS = DEFAULT_TTL_SECONDS
CACHE_MAX_ENTRIES = DEFAULT_MAX_ENTRIES
# 与 api_code_extend / rule_match 共用同一份 TTL+LRU 口径；缓存键都带 url，
# 换环境后不会沿用旧地址的结果。
_keywords_cache = TTLCache(ttl=CACHE_TTL_SECONDS, max_entries=1)
_ids_cache = TTLCache(ttl=CACHE_TTL_SECONDS, max_entries=CACHE_MAX_ENTRIES)
# put 阶段按 key 分锁，避免不同 keyword 的首次取数被一把全局锁串行化。
# 这里刻意不启用 singleflight：失败 / 空结果原因由每个调用方各自 _note 到
# reasons，合并并发会改变 candidate_select 过程日志条数（SSE 内容契约）。
_locks: dict[str, asyncio.Lock] = {}


def _lock_for(key: str) -> asyncio.Lock:
    """取 key 专属锁；只回收未被持有的多余锁，避免字典无限增长。"""
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    if len(_locks) > 2 * CACHE_MAX_ENTRIES:
        for stale_key, stale_lock in list(_locks.items()):
            if stale_key != key and not stale_lock.locked():
                _locks.pop(stale_key, None)
    return lock


def clear_cache() -> None:
    """显式清空缓存（测试 / 运营刷新）。"""
    _keywords_cache.clear()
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
    """返回 (HTTP status, 解析后的 JSON)，统一走 httpx 共享连接池。"""
    http_client = client or get_shared_client()
    response = await http_client.get(
        url, params=params, timeout=TimeoutPolicies.KEYWORDS.timeout()
    )
    return response.status_code, response.json()


async def get_keywords(
    client: httpx.AsyncClient | None = None,
    *,
    url: str = DEFAULT_KEYWORDS_URL,
    reasons: list[str] | None = None,
) -> list[str]:
    cache_key = f"{url}|keywords"
    cached = _keywords_cache.get(cache_key)
    if cached is not MISSING:
        return cached

    try:
        status, data = await _fetch_status_data(url, None, client)
        if status == 200:
            result_value = data.get("result", []) if isinstance(data, dict) else []
            if result_value is not None:
                values = result_value if isinstance(result_value, list) else []
                if not values:
                    _note(reasons, "关键词表接口返回空列表，未补充候选")
                else:
                    async with _lock_for(cache_key):
                        _keywords_cache.put(cache_key, list(values))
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
    if cached is not MISSING:
        return cached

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
            async with _lock_for(cache_key):
                _ids_cache.put(cache_key, list(result_value))
        return result_value
    except Exception as exc:  # noqa: BLE001
        logger.error("请求发生异常: {}", exc)
        _note(
            reasons,
            f"关键词「{keyword}」查知识ID异常（{type(exc).__name__}: {exc}），未补充候选",
        )
        return []
