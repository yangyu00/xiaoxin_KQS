"""进程内 TTL + LRU 缓存：统一各处「低频变动上游数据」的缓存口径。

集中处理：

- 过期判定与 LRU 淘汰（基于 OrderedDict，max_entries=0 表示不限条目数）；
- 值可以是空串 / 空列表等合法假值，用 ``MISSING`` 哨兵与「未命中」区分；
- ``__iter__`` 迭代未过期的键，便于排障与既有契约测试观察缓存内容；
- ``get_or_fetch`` 按 key 合并并发取数（singleflight），与 ``llm/cache.py`` 口径一致。

只缓存「成功且非空」的策略仍由各调用点决定，本组件不替业务做判断。
注意这是**进程内**缓存，多实例部署时各实例各有一份；跨实例共享请看
``app/infrastructure/redis_client.py`` 与 ``app/infrastructure/llm/cache.py``。
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

MISSING = object()


class TTLCache:
    def __init__(self, *, ttl: float, max_entries: int = 0) -> None:
        self.ttl = max(0.0, float(ttl))
        self.max_entries = max(0, int(max_entries))
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._inflight: dict[str, asyncio.Future] = {}

    def get(self, key: str) -> Any:
        """命中返回值（可能是空串等假值），未命中 / 已过期返回 MISSING。"""
        if self.ttl <= 0:
            return MISSING
        entry = self._store.get(key)
        if entry is None:
            return MISSING
        expires_at, value = entry
        if expires_at <= time.monotonic():
            del self._store[key]
            return MISSING
        self._store.move_to_end(key)
        return value

    def put(self, key: str, value: Any) -> None:
        if self.ttl <= 0:
            return
        self._store[key] = (time.monotonic() + self.ttl, value)
        self._store.move_to_end(key)
        while self.max_entries and len(self._store) > self.max_entries:
            self._store.popitem(last=False)

    def pop(self, key: str, default: Any = None) -> Any:
        entry = self._store.pop(key, None)
        return default if entry is None else entry[1]

    async def get_or_fetch(self, key: str, fetch: Callable[[], Awaitable[Any]]) -> Any:
        """按 key 合并并发取数（singleflight），口径与 ResponseCache 一致。

        只负责「同 key 只打一次上游」与失败不缓存；是否 put（成功且非空）由
        ``fetch`` 自行决定，保持「只缓存成功且非空」的策略仍在各调用点。
        Future 仅在本进程事件循环内有效，不进入 GraphState / SSE。
        """
        cached = self.get(key)
        if cached is not MISSING:
            return cached

        existing = self._inflight.get(key)
        if existing is not None:
            return await existing

        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        try:
            value = await fetch()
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
            return value
        finally:
            self._inflight.pop(key, None)

    def clear(self) -> None:
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)

    def __contains__(self, key: str) -> bool:
        return self.get(key) is not MISSING

    def __iter__(self) -> Iterator[str]:
        # 先清掉过期键，避免迭代时修改字典
        now = time.monotonic()
        stale = [k for k, (expires_at, _) in self._store.items() if expires_at <= now]
        for key in stale:
            del self._store[key]
        return iter(self._store)
