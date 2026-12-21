"""custom stream 事件的唯一形状构造与发射入口。

普通分支（answer_generation / redirection / candidate_select / get_similar_qa）
与 agent 分支（multi_api / ExecutorMiddleware / tools）此前各自拼装
``node_state="processing"`` 的 messages / logs 事件。这里把重复的形状构造收
成一处，各调用点仍传入自己的 ``get_stream_writer()``，因此：

- 事件字典的键与插入顺序逐字不变（routes.py 用 ``json.dumps`` 按插入序输出）；
- 既有测试对模块级 ``get_stream_writer`` 的 patch 全部继续生效；
- 不新增事件类型、不改 current_node、不碰 NodeSpec.emit 白名单。

``emitter`` 是 ``get_stream_writer()`` 返回的可调用对象，由调用方传入，
本模块不自行取流写入器，避免与 LangGraph 的运行上下文解绑。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

Emitter = Callable[[dict[str, Any]], None]


def emit(emitter: Emitter, event: dict[str, Any]) -> None:
    """把一个已构造好的事件交给调用方的流写入器。"""
    emitter(event)


def processing_event(
    event_type: str,
    current_node: str,
    output: Any,
    *,
    rid: str | None = None,
) -> dict[str, Any]:
    """构造处理中事件；rid 为 None 时不带 request_id 字段。"""
    event: dict[str, Any] = {
        "type": event_type,
        "current_node": current_node,
        "node_state": "processing",
        "output": output,
    }
    if rid is not None:
        event["request_id"] = rid
    return event


def emit_processing(
    emitter: Emitter,
    event_type: str,
    current_node: str,
    output: Any,
    *,
    rid: str | None = None,
) -> None:
    emit(emitter, processing_event(event_type, current_node, output, rid=rid))
