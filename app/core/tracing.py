"""全链路请求标识：基于 contextvars，跨 async task / 节点自动传递。

接入层为每个请求绑定一次 ID，之后日志、LLM 调用日志、节点事件与响应头都带同一 ID，
无需在业务函数之间层层传参。
"""
from __future__ import annotations

import re
import uuid
from contextvars import ContextVar

_NO_REQUEST = "-"
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_request_id: ContextVar[str] = ContextVar("request_id", default=_NO_REQUEST)


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def bind_request_id(value: str | None = None) -> str:
    """绑定请求 ID；外部传入值做白名单校验，防止日志注入，非法值自动生成。"""
    candidate = (value or "").strip()
    rid = candidate if _SAFE_ID.fullmatch(candidate) else new_request_id()
    _request_id.set(rid)
    return rid


def request_id() -> str:
    return _request_id.get()


def clear_request_id() -> None:
    _request_id.set(_NO_REQUEST)
