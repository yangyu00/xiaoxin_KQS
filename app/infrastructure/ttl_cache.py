"""进程内 TTL + LRU 缓存：统一各处「低频变动上游数据」的缓存口径。

替换 api_code_extend / keywords_client / rule_match 里各自手写的
``dict + time.monotonic() + asyncio.Lock``，集中处理：

- 过期判定与 LRU 淘汰（基于 OrderedDict，max_entries=0 表示不限条目数）；
- 值可以是空串 / 空列表等合法假值，用 ``MISSING`` 哨兵与「未命中」区分；
- ``__iter__`` 迭代未过期的键，便于排障与既有契约测试观察缓存内容。

只缓存「成功且非空」的策略仍由各调用点决定，本组件不替业务做判断。
注意这是**进程内**缓存，多实例部署时各实例各有一份；跨实例共享请看
``app/infrastructure/redis_client.py`` 与 ``app/infrastructure/llm/cache.py``。
"""
from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Iterator
from typing import Any

MISSING = object()


class TTLCache:
    def __init__(self, *, ttl: float, max_entries: int = 0) -> None:
        self.ttl = max(0.0, float(ttl))
        self.max_entries = max(0, int(max_entries))
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()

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
