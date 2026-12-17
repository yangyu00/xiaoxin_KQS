"""能开业务：余额查询薄适配（qryAccBalance）。

HTTP / token / 重试已合流到 client.py 的 NengkaiClient；本文件只保留
``get_balance_data(tel, client)`` 这一调用契约，客户端由 NKClient 显式注入。
"""
from __future__ import annotations

from typing import Any, Dict

from loguru import logger

from .client import NengkaiClient


async def get_balance_data(
    tel: Any, client: NengkaiClient | None = None
) -> Dict[str, Any]:
    if client is None:
        logger.error("能开余额查询缺少 NengkaiClient 注入")
        return {"error": "Failed to get data from balance 能开 API"}
    try:
        return await client.query_balance(str(tel))
    except Exception as exc:  # noqa: BLE001 - 与融合前一致，失败返回 error 字典
        logger.error("能开余额查询失败: {}", exc)
        return {"error": "Failed to get data from balance 能开 API"}
