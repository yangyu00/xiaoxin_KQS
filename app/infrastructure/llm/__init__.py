"""外部大模型调用能力域：客户端、调用参数与重试判定。

业务层只通过 ``LLMService`` 的公共方法访问模型，不再直接持有 ``ChatOpenAI`` 实例，
也不再调用下划线开头的内部方法。
"""
from app.infrastructure.llm.client import LLMService
from app.infrastructure.llm.config import LLMCallConfig
from app.infrastructure.llm.errors import is_retryable

__all__ = ["LLMService", "LLMCallConfig", "is_retryable"]
