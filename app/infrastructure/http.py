"""外部 HTTP 调用的共享客户端工厂。

集中管理连接池与默认超时，避免每个服务各自 ``httpx.AsyncClient(...)``。
"""
from __future__ import annotations

import httpx


def create_async_client(*, timeout: float = 100.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout,
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
    )
