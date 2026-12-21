"""结构化输出：pydantic 模型 / JSON Schema 校验 + 提示词约束。

不下发 ``response_format``（各 OpenAI 兼容端点支持程度不一，容易 400），
而是把 JSON Schema 作为输出约束追加到 system prompt，并在本地做严格校验；
校验失败抛 :class:`LLMValidationError`，由客户端决定是否做内容级重试。
"""
from __future__ import annotations

import json
from typing import Any

from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as jsonschema_validate
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from app.infrastructure.llm.errors import LLMValidationError


def schema_hint(
    *,
    response_model: type[BaseModel] | None = None,
    schema: dict[str, Any] | None = None,
) -> str:
    """生成追加到 system prompt 的输出约束片段；未启用时返回空串。"""
    if response_model is None and schema is None:
        return ""
    fragments: list[str] = [
        "\n\n# 输出结构约束（必须严格遵守）",
        "仅输出一个合法的 JSON，不要任何额外文字或 markdown 代码块。",
    ]
    if response_model is not None:
        if not (isinstance(response_model, type) and issubclass(response_model, BaseModel)):
            raise TypeError("response_model 必须是 pydantic.BaseModel 的子类")
        fragments.append("输出必须满足以下 JSON Schema：")
        fragments.append(json.dumps(response_model.model_json_schema(), ensure_ascii=False))
    elif schema is not None:
        fragments.append("输出必须满足以下 JSON Schema：")
        fragments.append(json.dumps(schema, ensure_ascii=False))
    return "\n".join(fragments)


def schema_signature(
    *,
    response_model: type[BaseModel] | None = None,
    schema: dict[str, Any] | None = None,
) -> str:
    """用于缓存键，保证不同校验口径的结果不互相污染。"""
    if response_model is not None:
        return f"model:{response_model.__module__}.{response_model.__qualname__}"
    if schema is not None:
        return "schema:" + json.dumps(schema, ensure_ascii=False, sort_keys=True)
    return "none"


def validate_parsed(
    value: Any,
    *,
    response_model: type[BaseModel] | None = None,
    schema: dict[str, Any] | None = None,
) -> Any:
    """校验并规范化为调用方可直接使用的对象；失败抛 LLMValidationError。"""
    if response_model is not None:
        try:
            obj = response_model.model_validate(value)
        except PydanticValidationError as exc:
            raise LLMValidationError(f"pydantic 校验失败: {exc}") from exc
        return obj.model_dump()
    if schema is not None:
        try:
            jsonschema_validate(value, schema)
        except JsonSchemaValidationError as exc:
            raise LLMValidationError(f"JSON Schema 校验失败: {exc.message}") from exc
    # 未启用校验时不改变原有返回类型（对象 / 数组均可，业务层自行判断）
    return value
