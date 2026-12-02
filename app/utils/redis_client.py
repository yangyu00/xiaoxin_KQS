import json
import redis.asyncio as redis
from typing import Any, Optional
from loguru import logger
from app.core.config import config


class RedisClient:
    """
    Redis 异步客户端单例，使用连接池管理连接。
    """
    _instance: Optional["RedisClient"] = None
    _client: Optional[redis.Redis] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(RedisClient, cls).__new__(cls)
        return cls._instance

    def __init__(self):
        if self._client is None:
            self._init_pool()

    def _init_pool(self):
        """初始化 Redis 连接池"""
        try:
            self._client = redis.Redis(
                host=config.REDIS.HOST,
                port=config.REDIS.PORT,
                db=config.REDIS.DB,
                password=config.REDIS.PASSWORD,
                decode_responses=True,
                max_connections=config.REDIS.MAX_CONNECTIONS,
                socket_connect_timeout=5.0,
                socket_timeout=5.0,
            )
            logger.info(
                f"Redis 连接池初始化成功: {config.REDIS.HOST}:{config.REDIS.PORT}"
            )
        except Exception as e:
            logger.error(f"Redis 连接池初始化失败: {str(e)}")
            raise

    @property
    def client(self) -> redis.Redis:
        if self._client is None:
            raise RuntimeError("Redis 客户端未初始化")
        return self._client

    async def get(self, key: str) -> Optional[Any]:
        """获取缓存"""
        try:
            data = await self.client.get(key)
            if data:
                return json.loads(data)
            return None
        except Exception as e:
            logger.error(f"Redis GET 错误 [{key}]: {str(e)}")
            return None

    async def set(self, key: str, value: Any, expire_seconds: int = None) -> bool:
        """设置缓存"""
        try:
            expire = expire_seconds or config.REDIS.DEFAULT_EXPIRE_SECONDS
            await self.client.setex(key, expire, json.dumps(value, ensure_ascii=False))
            return True
        except Exception as e:
            logger.error(f"Redis SET 错误 [{key}]: {str(e)}")
            return False

    async def delete(self, key: str) -> bool:
        """删除缓存"""
        try:
            await self.client.delete(key)
            return True
        except Exception as e:
            logger.error(f"Redis DELETE 错误 [{key}]: {str(e)}")
            return False

    async def close(self):
        """关闭连接池"""
        if self._client:
            await self._client.close()
            logger.info("Redis 连接池已关闭")


# 全局单例实例
redis_client = RedisClient()
