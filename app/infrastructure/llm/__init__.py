"""外部大模型调用能力域：客户端、调用参数、配额、缓存、熔断与结构化校验。

业务层只通过 ``LLMService`` 的公共方法访问模型，不再直接持有 ``ChatOpenAI`` 实例，
也不再调用下划线开头的内部方法。
"""
from app.infrastructure.llm.cache import ResponseCache
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.client import LLMService
from app.infrastructure.llm.config import LLMCallConfig
from app.infrastructure.llm.errors import (
    CircuitOpenError,
    LLMContentError,
    LLMValidationError,
    is_retryable,
)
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
    "LLMValidationError",
    "is_retryable",
    "schema_hint",
    "validate_parsed",
]
