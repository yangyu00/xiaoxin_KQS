"""Redis 异步客户端：一个模块级共享实例，配置显式注入。"""
from __future__ import annotations

import json
from typing import Any

import redis.asyncio as redis
from loguru import logger

from app.core.settings import RedisSettings, settings


class RedisClient:
    def __init__(self, config: RedisSettings) -> None:
        self._default_expire = config.default_expire_seconds
        self.client: redis.Redis = redis.Redis(
            host=config.host,
            port=config.port,
            db=config.db,
            password=config.password,
            decode_responses=True,
            max_connections=config.max_connections,
            socket_connect_timeout=5.0,
            socket_timeout=5.0,
        )
        logger.info("Redis 连接池已初始化: {}:{}", config.host, config.port)

    async def get(self, key: str) -> Any | None:
        try:
            data = await self.client.get(key)
            return json.loads(data) if data else None
        except Exception as exc:  # noqa: BLE001
            logger.error("Redis GET 错误 [{}]: {}", key, exc)
            return None

    async def set(self, key: str, value: Any, expire_seconds: int | None = None) -> bool:
        try:
            await self.client.setex(
                key,
                expire_seconds or self._default_expire,
                json.dumps(value, ensure_ascii=False),
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("Redis SET 错误 [{}]: {}", key, exc)
            return False

    async def delete(self, key: str) -> bool:
        try:
            await self.client.delete(key)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("Redis DELETE 错误 [{}]: {}", key, exc)
            return False

    async def close(self) -> None:
        await self.client.close()


redis_client = RedisClient(settings.REDIS)
