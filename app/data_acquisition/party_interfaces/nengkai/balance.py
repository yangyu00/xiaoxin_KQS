"""能开业务：余额查询薄适配（qryAccBalance）。

HTTP / token / 重试已合流到 client.py 的共享 NengkaiClient；本文件只保留
``get_balance_data(tel)`` 这一调用契约，供 NKClient 与 answer_generation 复用，
不再内嵌任何地址或凭据。
"""
from __future__ import annotations

from typing import Any, Dict

from loguru import logger

from .client import get_shared_client


async def get_balance_data(tel: Any) -> Dict[str, Any]:
    try:
        return await get_shared_client().query_balance(str(tel))
    except Exception as exc:  # noqa: BLE001 - 与融合前一致，失败返回 error 字典
        logger.error("能开余额查询失败: {}", exc)
        return {"error": "Failed to get data from balance 能开 API"}
