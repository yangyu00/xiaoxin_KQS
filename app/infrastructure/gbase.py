"""GBase 异步连接池。

连接参数由 ``settings.GBASE`` 从环境读取，源码中不含连接参数。"""
from __future__ import annotations

from typing import Any

import aiomysql
from loguru import logger

from app.core.settings import GBaseSettings, settings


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
            )
            logger.info("GBase 连接池已建立: {}:{}", self._config.host, self._config.port)
        return self._pool

    @property
    def pool(self):
        if self._pool is None:
            raise RuntimeError("GBase 连接池尚未建立，请先调用 connect()")
        return self._pool

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None


async def get_asyncDB2(db_name: str = "opera"):
    """返回 ``(pool, instance)`` 二元组，供调用方同时持有连接池与实例。"""
    instance = GBasePool(settings.GBASE, db_name=db_name)
    return await instance.connect(), instance
