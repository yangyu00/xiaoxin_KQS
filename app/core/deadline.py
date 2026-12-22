"""请求级截止时间预算：一处绑定，各层按剩余预算收敛自身超时。

与 ``core/tasks.py`` 同一套 contextvars 传递策略：LangGraph 内部创建的子任务
复制的是 context 引用，因此在 HTTP 层 ``bind_deadline`` 之后，工作流节点、
Agent 子图与后台预取任务读到的都是同一次请求的剩余预算。

只提供「剩余多少」与「把自身超时压到剩余预算内」，不负责取消：超时收尾仍由
HTTP 层（发 [DONE] / 返回已收集结果）与 ``cancel_request_tasks`` 统一负责，
避免出现多层互相 cancel 导致事件形状变化。

未绑定时（单测 / 独立调用 / 后台脚本）``remaining()`` 返回 None，
``capped()`` 原样返回调用方自身的超时值，不改变任何既有契约。
"""
from __future__ import annotations

from contextvars import ContextVar
from time import monotonic

_deadline_var: ContextVar[float | None] = ContextVar("request_deadline", default=None)


def bind_deadline(seconds: float) -> float:
    """绑定本次请求的绝对截止时刻（monotonic），返回该时刻。"""
    deadline = monotonic() + max(0.0, float(seconds))
    _deadline_var.set(deadline)
    return deadline


def clear_deadline() -> None:
    """请求结束时解绑，避免 context 复用把上一轮的预算带到下一轮。"""
    _deadline_var.set(None)


def remaining() -> float | None:
    """剩余预算（秒）；未绑定返回 None，已到期返回 0.0。"""
    deadline = _deadline_var.get()
    if deadline is None:
        return None
    return max(0.0, deadline - monotonic())


def capped(timeout: float) -> float:
    """把单层超时收敛到剩余预算内：``min(自身超时, 剩余预算)``。

    未绑定预算时恒等于 ``timeout``，因此各调用点无需区分「是否运行在请求里」。
    """
    own = max(0.0, float(timeout))
    left = remaining()
    return own if left is None else min(own, left)
