"""Agent 侧工具监控事件的返回值解析（零第三方依赖）。"""
from __future__ import annotations

import json
from typing import Any


def maybe_json(content: Any) -> Any:
    """工具返回值可能是 JSON 字符串；解析失败或本非字符串时原样返回。"""
    if isinstance(content, str):
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            return content
    return content
