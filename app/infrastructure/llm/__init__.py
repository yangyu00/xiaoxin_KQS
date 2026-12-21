"""外部大模型调用能力域：客户端、调用参数、配额、缓存、熔断与结构化校验。

业务层只通过 ``LLMService`` 的公共方法访问模型。
"""
from app.core.llm_call_config import LLMCallConfig
from app.infrastructure.llm.cache import ResponseCache
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.client import LLMService
from app.infrastructure.llm.errors import (
    CircuitOpenError,
    LLMContentError,
    LLMContentExhaustedError,
    LLMValidationError,
    is_retryable,
)
from app.infrastructure.llm.governance import CallGovernor
from app.infrastructure.llm.policy import CallPolicy, build_chat_kwargs
from app.infrastructure.llm.ratelimit import LLMRateLimiter
from app.infrastructure.llm.structured import schema_hint, validate_parsed

__all__ = [
    "LLMService",
    "LLMCallConfig",
    "LLMRateLimiter",
    "ResponseCache",
    "CircuitBreaker",
    "CircuitState",
    "CircuitOpenError",
    "LLMContentError",
    "LLMContentExhaustedError",
    "LLMValidationError",
    "is_retryable",
    "schema_hint",
    "validate_parsed",
    "CallPolicy",
    "build_chat_kwargs",
    "CallGovernor",
]
