"""调用异常的可重试判定与领域异常。

只重试「上游临时不可用」：连接失败、超时、429、5xx、协议中断。
4xx（除 408/409/425/429）属请求本身有问题，重试只会重复消耗额度；
未分类异常默认不重试，避免把代码缺陷放大成多次调用。
"""
from __future__ import annotations

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError

_RETRYABLE_4XX = frozenset({408, 409, 425, 429})


class CircuitOpenError(RuntimeError):
    """熔断打开时的快速失败；有备用端点时由客户端改走备用。"""


class LLMValidationError(ValueError):
    """结构化输出校验失败；属于内容问题，可走内容级重试。"""


class LLMContentError(ValueError):
    """返回内容不可解析或为空；属于内容问题，可走内容级重试。"""


def is_retryable(exc: BaseException) -> bool:
    """判断该异常是否值得再试一次（仅传输层）。"""
    if isinstance(exc, (CircuitOpenError, LLMValidationError, LLMContentError)):
        return False
    if isinstance(exc, (APIConnectionError, APITimeoutError, RateLimitError)):
        return True
    if isinstance(exc, APIStatusError):
        status = getattr(exc, "status_code", None)
        if not isinstance(status, int):
            return False
        return status in _RETRYABLE_4XX or status >= 500
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return False
