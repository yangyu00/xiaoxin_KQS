"""响应缓存 + 并发幂等去重（singleflight）。

- 相同 (模型 / 端点 / 调用类型 / 提示词 / 结构化约束) 的非流式调用复用结果；
- 并发的相同调用合并为一次上游请求，其余等待同一 Future，避免投机并行 /
  重复点击把同一 prompt 打多次；
- 失败结果不缓存；流式调用不缓存（逐块推送有状态，重放会破坏 SSE 语义）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

_MISSING = object()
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
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._inflight: dict[str, asyncio.Future] = {}
        self.hits = 0
        self.dedup_hits = 0

    def get(self, key: str) -> Any:
        if not self.enabled or self.ttl <= 0:
            return _MISSING
        entry = self._store.get(key)
        if entry is None:
            return _MISSING
        expires_at, value = entry
        if expires_at < time.monotonic():
            del self._store[key]
            return _MISSING
        self._store.move_to_end(key)
        self.hits += 1
        return value

    def put(self, key: str, value: Any) -> None:
        if not self.enabled or self.ttl <= 0:
            return
        self._store[key] = (time.monotonic() + self.ttl, value)
        self._store.move_to_end(key)
        while len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()

    async def get_or_run(self, key: str, producer: Callable[[], Awaitable[T]]) -> T:
        hit = self.get(key)
        if hit is not _MISSING:
            return hit

        existing = self._inflight.get(key)
        if existing is not None:
            self.dedup_hits += 1
            return await existing

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._inflight[key] = future
        try:
            value = await producer()
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
            # 读取一次异常，避免无等待者时出现 "Future exception was never retrieved"
            if future.done() and not future.cancelled():
                future.exception()
            raise
        else:
            if not future.done():
                future.set_result(value)
            self.put(key, value)
            return value
        finally:
            self._inflight.pop(key, None)

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(self._store),
            "inflight": len(self._inflight),
            "hits": self.hits,
            "dedup_hits": self.dedup_hits,
        }
