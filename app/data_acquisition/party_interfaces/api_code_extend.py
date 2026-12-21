"""按 optionKey 查询接口编码的扩展说明（用于日志与前端展示）。

复用共享 httpx 连接池；结果按 optionKey 做进程内 TTL 缓存，避免每个
请求都向外部服务重拉同一份低频变动的说明文本。
"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx
from loguru import logger

from app.core.defaults import API_CODE_EXTEND_URL as DEFAULT_API_CODE_EXTEND_URL
from app.infrastructure.http import TimeoutPolicies, get_shared_client
from app.infrastructure.ttl_cache import MISSING, TTLCache

# 独立调用 / 测试的占位值来自 app/core/defaults.py；生产地址由 AppContext 注入。
CACHE_TTL_SECONDS = 300.0
CACHE_MAX_ENTRIES = 256

# 与 keywords_client / rule_match 共用同一份 TTL+LRU 口径；_cache_lock 仍负责
# 「同一 key 的并发请求合并为一次上游调用」（singleflight）。
_cache = TTLCache(ttl=CACHE_TTL_SECONDS, max_entries=CACHE_MAX_ENTRIES)
_cache_lock = asyncio.Lock()


def clear_cache() -> None:
    """供测试 / 配置热更新显式清空缓存。"""
    _cache.clear()


async def get_api_code_extend(
    option_key: str,
    client: httpx.AsyncClient | None = None,
    *,
    url: str = DEFAULT_API_CODE_EXTEND_URL,
) -> str:
    """返回 optionKey 对应的 result 值；失败 / 无数据 / 非 200 返回空串。

    ``url`` 由调用方注入；缓存键带上 url，避免换环境后沿用旧地址的结果。
    """
    cache_key = f"{url}|{option_key}"
    cached = _cache.get(cache_key)
    if cached is not MISSING:
        return cached

    async with _cache_lock:
        cached = _cache.get(cache_key)
        if cached is not MISSING:
            return cached
        value = await _fetch(option_key, client, url)
        if not value:
            # 失败 / 无数据 / 非 200 不写入 TTL 缓存，与 keywords_client 口径一致：
            # 避免把上游一次故障缓存成一整个 TTL 的空说明。
            _cache.pop(cache_key)
            return value
        _cache.put(cache_key, value)
        return value


async def _fetch(
    option_key: str, client: httpx.AsyncClient | None, url: str
) -> str:
    http_client = client or get_shared_client()
    try:
        response = await http_client.get(
            url,
            params={"optionKey": option_key},
            timeout=TimeoutPolicies.AUX.timeout(),
        )
        if response.status_code == 200:
            data: Any = response.json()
            if isinstance(data, dict) and data.get("result") is not None:
                return str(data["result"])
            logger.warning("api_code_extend 返回成功但 result 为空: {}", data)
            return ""
        logger.error("API 请求失败，状态码: {}", response.status_code)
        return ""
    except Exception as exc:  # noqa: BLE001 - 展示型增强，失败只降级
        logger.error("请求发生异常: {}", exc)
        return ""
