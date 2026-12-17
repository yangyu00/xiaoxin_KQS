"""get_knowledge 返回 action: call_tool 时的确定性分发（零第三方依赖）。

融合前靠系统提示里的「指令提取 / 批量执行」让模型自行决定调用，属于模型自由度；
本模块把 action 的执行收敛为代码路由：工具实现以 handler 注入，结果并入
get_knowledge 返回的 tool_result 字段，并为每次实调发出与 awrap_tool_call
同形状的 tool_monitor 事件。

tool_parameters 允许是单个 dict（原契约）或 dict 列表（多工具扩展），
多工具顺序执行、tool_result 为结果数组。
"""
from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

ToolHandler = Callable[[dict[str, Any], dict[str, Any]], Awaitable[str]]
Monitor = Callable[[dict[str, Any]], None]


def _maybe_json(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            return content
    return content


def normalize_actions(actions: Any) -> list[dict[str, Any]]:
    """把 tool_parameters / actions 归一化成 [{tool_to_call, parameters}]。"""
    if isinstance(actions, dict):
        items: list[Any] = [actions]
    elif isinstance(actions, list):
        items = actions
    else:
        return []

    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool_to_call") or "")
        params = item.get("tool_parameters")
        if not isinstance(params, dict):
            params = item.get("parameters")
        if not tool_name or not isinstance(params, dict):
            continue
        result.append({"tool_to_call": tool_name, "parameters": dict(params)})
    return result


async def run_actions(
    actions: Any,
    *,
    state: dict[str, Any],
    handlers: dict[str, ToolHandler],
    emit_monitor: Monitor,
) -> Any:
    """顺序执行全部 action，返回单个结果或结果数组；未知工具返回结构化错误串。"""
    todo = normalize_actions(actions)
    if not todo:
        return None

    results: list[Any] = []
    for action in todo:
        tool_name = action["tool_to_call"]
        params = action["parameters"]
        started = time.perf_counter()
        handler = handlers.get(tool_name)
        if handler is None:
            content = json.dumps(
                {"code": 1, "msg": f"不支持的确定性工具调用：{tool_name}"},
                ensure_ascii=False,
            )
        else:
            try:
                content = await handler(params, state)
            except Exception as exc:  # noqa: BLE001 - 与工具层一致，错误串回给模型
                content = json.dumps(
                    {"code": 1, "msg": f"确定性工具调用失败：{exc}"},
                    ensure_ascii=False,
                )
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        emit_monitor({
            "type": "tool_monitor",
            "tool_name": tool_name,
            "input_args": params,
            "duration_ms": duration_ms,
            "response_data": _maybe_json(content),
        })
        results.append(_maybe_json(content))

    return results[0] if len(results) == 1 else results
