"""LLM 调用参数（非凭据）。

与 ``LLMSettings`` 分离：后者是端点身份（model / api_key / base_url / temperature），
本对象是调用策略，两类模型共用一份，由 ``AppContext`` 从 ``Settings.LLM_CALL`` 装配。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LLMCallConfig:
    """一次调用的重试、超时与生成约束。

    ``max_retries`` 指首次失败后的重试次数，不含首次调用；
    ``timeout`` 交给 ChatOpenAI 作为整体请求超时，SDK 自带重试被显式关掉，
    避免与本模块的重试叠加放大上游压力。
    """

    timeout: float = 60.0
    stream_read_timeout: float = 60.0
    max_retries: int = 2
    retry_backoff_base: float = 0.5
    retry_backoff_max: float = 8.0
    retry_jitter: float = 0.25
    max_tokens: int | None = None
    top_p: float | None = None
    stop: tuple[str, ...] = ()
