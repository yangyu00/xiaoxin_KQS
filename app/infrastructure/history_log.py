"""历史会话日志查询：统一走共享 httpx 连接池（可注入）。"""
from __future__ import annotations

from typing import Any

import httpx
from loguru import logger

from app.core.settings import settings
from app.infrastructure.http import TimeoutPolicies, get_shared_client


async def get_history_log(
    talkId: str,
    client: httpx.AsyncClient | None = None,
) -> str:
    """按 talkId 从 HISTORY_LOG_URL 获取历史日志：取响应 result.logs。

    失败、无数据或非 200 返回空字符串（不返回 None）。
    """
    http_client = client or get_shared_client()
    try:
        response = await http_client.get(
            settings.HISTORY_LOG_URL,
            params={"talkId": talkId},
            timeout=TimeoutPolicies.AUX.timeout(),
        )
        if response.status_code != 200:
            logger.error("API 请求失败，状态码: {}", response.status_code)
            return ""
        data: Any = response.json()
        result = data.get("result", {}) if isinstance(data, dict) else {}
        result_value = result.get("logs") if isinstance(result, dict) else None
        if result_value is not None:
            return str(result_value)
        logger.warning("history_log 返回成功但 result 为空: {}", data)
        return ""
    except Exception as exc:  # noqa: BLE001 - 历史恢复失败由 skip_connection 降级
        logger.error("请求发生异常: {}", exc)
        return ""
