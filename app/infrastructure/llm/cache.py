"""响应缓存 + 并发幂等去重（singleflight）。

- 相同 (模型 / 端点 / 调用类型 / 提示词 / 结构化约束) 的非流式调用复用结果；
- 并发的相同调用合并为一次上游请求，其余等待同一 Future，避免投机并行 /
  重复点击把同一 prompt 打多次；
- 失败结果不缓存；流式调用不缓存（逐块推送有状态，重放会破坏 SSE 语义）。

TTL+LRU 存储与 singleflight 均复用 ``app/infrastructure/ttl_cache.py`` 的统一
内核；本层只保留 LLM 特有的三件事：``enabled`` 开关、命中统计、成功结果写回。
对外 API 与 ``stats()`` 键集合保持不变。
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from app.infrastructure.ttl_cache import MISSING, SingleFlight, TTLCache

T = TypeVar("T")


def make_cache_key(parts: dict[str, Any]) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ResponseCache:
    def __init__(
        self,
        *,
        enabled: bool = True,
        ttl: float = 300.0,
        max_entries: int = 512,
    ) -> None:
        self.enabled = enabled
        self.ttl = max(0.0, float(ttl))
        self.max_entries = max(1, int(max_entries))
        # enabled=False 等价于 ttl=0：内核的 get / put 都退化为不缓存。
        self._cache = TTLCache(
            ttl=self.ttl if self.enabled else 0.0,
            max_entries=self.max_entries,
        )
        self._flight = SingleFlight()
        self.hits = 0
        self.dedup_hits = 0

    def get(self, key: str) -> Any:
        hit = self._cache.get(key)
        if hit is MISSING:
            return MISSING
        self.hits += 1
        return hit

    def put(self, key: str, value: Any) -> None:
        self._cache.put(key, value)

    def clear(self) -> None:
        self._cache.clear()

    async def get_or_run(self, key: str, producer: Callable[[], Awaitable[T]]) -> T:
        hit = self.get(key)
        if hit is not MISSING:
            return hit
        value, deduped = await self._flight.run(key, producer)
        if deduped:
            self.dedup_hits += 1
        else:
            # 只有真正打了上游的调用写缓存，等待者不重复 put。
            self.put(key, value)
        return value

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(self._cache),
            "inflight": len(self._flight),
            "hits": self.hits,
            "dedup_hits": self.dedup_hits,
        }
