"""日志上下文截断：供 LLM 客户端与治理回调共用，避免两处各写一份。"""
from __future__ import annotations

from typing import Any

MAX_LOG_CONTEXT_CHARS = 2000


def clip_log_context(text: Any) -> str:
    """保留首尾、截断中段，防止长提示词/业务数据把故障期日志放大。"""
    value = str(text)
    if len(value) <= MAX_LOG_CONTEXT_CHARS:
        return value
    head = MAX_LOG_CONTEXT_CHARS // 2
    tail = MAX_LOG_CONTEXT_CHARS - head
    return (
        f"{value[:head]}\n... [已截断 {len(value) - MAX_LOG_CONTEXT_CHARS} 字符] ...\n"
        f"{value[-tail:]}"
    )
