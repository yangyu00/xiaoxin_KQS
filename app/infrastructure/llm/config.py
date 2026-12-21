"""LLM 调用参数（非凭据）。

与 ``LLMSettings`` 分离：后者是端点身份（model / api_key / base_url / temperature），
本对象是调用策略，三类模型共用一份，由 ``AppContext`` 从 ``Settings.LLM_CALL`` 装配。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LLMCallConfig:
    """一次调用的重试、超时、限流、缓存、熔断与结构化约束。

    ``max_retries`` 指首次失败后的传输层重试次数；``content_retries`` 指
    JSON 不可解析 / 空文本 / 结构校验失败后的内容级重试次数，两者独立计数。
    SDK 自带重试被显式关掉，避免与本模块重试叠加上游压力。
    """

    # 传输层
    timeout: float = 60.0
    stream_read_timeout: float = 60.0
    max_retries: int = 2
    retry_backoff_base: float = 0.5
    retry_backoff_max: float = 8.0
    retry_jitter: float = 0.25
    max_tokens: int | None = None

    # 全局配额（0 = 不限）
    rpm: int = 0
    tpm: int = 0
    rate_limit_max_wait: float = 60.0

    # 响应缓存 / 并发幂等
    cache_enabled: bool = True
    cache_ttl: float = 300.0
    cache_max_entries: int = 512

    # 内容级重试
    content_retries: int = 1

    # 熔断与备用端点
    cb_failure_threshold: int = 5
    cb_recovery_timeout: float = 30.0
    cb_half_open_max: int = 1

    # 结构化输出
    structured_prompt_hint: bool = True

    # Agent（create_agent 裸 ChatOpenAI）链路的可选对齐开关。
    # 由 Settings.LLM_CALL 统一装配，支持部署期用 -e / export 注入
    # AGENT_LLM_MAX_RETRIES 与 AGENT_FALLBACK_ON_FIRST_ERROR；这两项刻意不列入
    # .env / .env.example，77 键集合与 SELF_HOST 注入口径保持冻结。
    # 默认全关 = 改造前行为，开启方式与影响见 tests/test_l2_contract_golden.py。
    agent_max_retries: int = 0
    agent_fallback_on_first_error: bool = False
