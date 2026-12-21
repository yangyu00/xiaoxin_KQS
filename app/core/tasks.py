"""请求级后台任务注册表（基于 contextvars）。

工作流里的投机预取（如时间范围解析）不能把 ``asyncio.Task`` 直接交给
LangGraph 状态去"随缘"回收：客户端断连或节点提前结束时，任务可能悬挂。
这里把任务登记到当前请求的上下文，由 HTTP 层在 ``finally`` 中统一取消并
回收异常，保证一次请求不留下活协程。

与 ``GraphState`` 解耦：注册表只在本进程、本请求的协程链内可见，
不进入状态、不进 SSE、不需要序列化。
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from typing import Any

from loguru import logger

_tasks: ContextVar[set[asyncio.Task] | None] = ContextVar("request_tasks", default=None)
_TIME_INFO_KEY = "time_info"
_time_slots_var: ContextVar[dict[str, asyncio.Task] | None] = ContextVar(
    "time_info_slots", default=None
)


def _time_slots() -> dict[str, asyncio.Task]:
    """取得请求级共享的可变槽位容器（与 _tasks 同一套 context 传递策略）。

    ContextVar 存的是**可变字典**：LangGraph 内部创建的子任务复制的是引用，
    因此在某个子节点写入的预取 Task，另一个子节点（info_query）与 HTTP 层
    都能看到。若改用 ``_var.set(task)`` 替换值，写入只留在子任务的 context 副本里，
    父 / 兄弟节点读不到，预取会白做并在请求结束时被取消。
    """
    slots = _time_slots_var.get()
    if slots is None:
        slots = {}
        _time_slots_var.set(slots)
    return slots


def bind_request_tasks() -> set[asyncio.Task]:
    """在 HTTP 层绑定共享注册表与共享时间预取槽容器。

    ContextVar 存的是可变集合 / 字典：LangGraph 内部创建的子任务会复制该引用，
    子节点里 spawn 的任务因此能被 HTTP 层的 finally 统一看到并回收。
    """
    registry: set[asyncio.Task] = set()
    _tasks.set(registry)
    _time_slots_var.set({})
    return registry


def set_time_info(task: asyncio.Task | None) -> None:
    """登记时间解析预取任务；写入共享槽位，对本请求的 context 链可见。"""
    slots = _time_slots()
    if task is None:
        slots.pop(_TIME_INFO_KEY, None)
    else:
        slots[_TIME_INFO_KEY] = task


def take_time_info() -> asyncio.Task | None:
    """取出并清空时间解析预取任务，保证一次请求只收割一次。"""
    return _time_slots().pop(_TIME_INFO_KEY, None)


def spawn(coro: Any) -> asyncio.Task:
    """创建后台任务并登记到当前请求共享的注册表。"""
    task = asyncio.create_task(coro)
    registry = _tasks.get()
    if registry is None:
        # 无 HTTP 层绑定（单测 / 独立调用）时自建，避免任务完全失控
        registry = set()
        _tasks.set(registry)
    registry.add(task)
    task.add_done_callback(registry.discard)
    return task


async def cancel_request_tasks() -> int:
    """取消并回收当前请求仍未结束的后台任务，返回取消数量。"""
    registry = _tasks.get()
    if not registry:
        return 0
    pending = [t for t in registry if not t.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    # 读取一次异常，避免 "Future exception was never retrieved"
    for task in registry:
        if task.done() and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.debug("后台预取任务异常（已回收）: {}", exc)
    registry.clear()
    return len(pending)
