"""GBase 异步连接池（甲方侧数据库）。

连接参数由 ``settings.GBASE`` 从环境读取；池的老化 / 容量参数在此集中声明，
避免数据库侧 wait_timeout 回收连接后，长跑进程拿到失效连接。
"""
from __future__ import annotations

import asyncio
from typing import Any

import aiomysql
from loguru import logger

from app.core.settings import GBaseSettings

# 小于常见数据库 wait_timeout（默认 8 小时），主动回收老化连接
POOL_RECYCLE_SECONDS = 1800
POOL_MINSIZE = 1
POOL_MAXSIZE = 10
CONNECT_TIMEOUT_SECONDS = 5.0
PROBE_TIMEOUT_SECONDS = 2.0


class GBasePool:
    def __init__(self, config: GBaseSettings, *, db_name: str | None = None) -> None:
        self._config = config
        self._db_name = db_name or config.db
        self._pool: Any = None

    async def connect(self):
        """建立（或复用）连接池并返回它。"""
        if self._pool is None:
            self._pool = await aiomysql.create_pool(
                host=self._config.host,
                port=self._config.port,
                user=self._config.user,
                password=self._config.password,
                db=self._db_name,
                charset=self._config.charset,
                cursorclass=aiomysql.DictCursor,
                autocommit=True,
                minsize=POOL_MINSIZE,
                maxsize=POOL_MAXSIZE,
                pool_recycle=POOL_RECYCLE_SECONDS,
                connect_timeout=CONNECT_TIMEOUT_SECONDS,
            )
            logger.info(
                "GBase 连接池已建立: {}:{} (minsize={}, maxsize={}, recycle={}s)",
                self._config.host,
                self._config.port,
                POOL_MINSIZE,
                POOL_MAXSIZE,
                POOL_RECYCLE_SECONDS,
            )
        return self._pool

    @property
    def pool(self):
        if self._pool is None:
            raise RuntimeError("GBase 连接池尚未建立，请先调用 connect()")
        return self._pool

    async def probe(self) -> bool:
        """轻量探活：借还一个连接并执行 SELECT 1，供 readiness 使用。"""
        if self._pool is None:
            return False

        async def _check() -> bool:
            async with self._pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SELECT 1")
                    return True

        try:
            return await asyncio.wait_for(_check(), timeout=PROBE_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - 探测失败即视为不就绪
            logger.debug("GBase 探活失败: {}", exc)
            return False

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None
