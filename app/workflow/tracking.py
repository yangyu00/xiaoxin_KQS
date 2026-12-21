"""节点可观测性：计时、事件发射与统一异常兜底。

节点差异由 ``NodeSpec`` 声明，执行逻辑在 ``make_node`` 中只实现一份。"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import wraps
from time import perf_counter
from typing import TYPE_CHECKING, Any

from langgraph.config import get_stream_writer
from loguru import logger

from app.core.stream_events import emit_processing
from app.core.tracing import request_id
from app.domain.state import GraphState

if TYPE_CHECKING:
    from app.bootstrap import AppContext

NodeHandler = Callable[[GraphState, "AppContext"], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class NodeSpec:
    """一个工作流节点的声明式描述。"""

    name: str
    handler: NodeHandler
    description: str = ""
    emit: tuple[str, ...] = ()
    error_prefix: str = ""
    on_error: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # on_error 的值要经 make_node 的 emit 白名单才会进 SSE logs 事件；
        # 不在 emit 里的兜底键只会静默写进 GraphState，属于死配置。
        outside = set(self.on_error) - set(self.emit)
        if outside:
            raise ValueError(
                f"NodeSpec {self.name}: on_error 的 {sorted(outside)} 不在 emit 白名单内，"
                "兜底值不会随 logs 事件下发，请在 emit 中声明或删除该兜底项"
            )


def _next_duration_key(name: str, durations: Mapping[str, float]) -> str:
    """同一节点可能被循环多次执行，用 #2/#3… 记录，无次数上限。"""
    used = sum(1 for key in durations if key == name or key.startswith(f"{name}#"))
    return name if used == 0 else f"{name}#{used + 1}"


def make_node(spec: NodeSpec, ctx: AppContext) -> Callable:
    """把 ``(state, ctx) -> patch`` 适配成 LangGraph 所需的 ``state -> patch``。

    节点事件无条件写入 LangGraph custom stream（`get_stream_writer()`）；
    `routes.py` 以 ``stream_mode="custom"`` 消费。
    """

    @wraps(spec.handler)
    async def node(state: GraphState) -> dict[str, Any]:
        emit = get_stream_writer()

        if spec.description:
            emit_processing(
                emit, "messages", spec.name, spec.description, rid=request_id()
            )

        started = perf_counter()
        try:
            patch = dict(await spec.handler(state, ctx))
        except Exception as exc:  # noqa: BLE001 - 单节点失败不应打断整条图
            logger.exception("节点 {} 执行失败", spec.name)
            patch = dict(spec.on_error)
            patch["error"] = (
                f"{spec.error_prefix}: {exc}" if spec.error_prefix else str(exc)
            )
        duration = perf_counter() - started

        durations = dict(state.get("node_durations") or {})
        durations[_next_duration_key(spec.name, durations)] = duration
        total_duration = (state.get("total_duration") or 0.0) + duration

        full_result: dict[str, Any] = {
            "current_node": spec.name,
            **patch,
            "node_durations": durations,
            "total_duration": total_duration,
        }

        event: dict[str, Any] = {
            "type": "logs",
            "current_node": spec.name,
            "node_duration": duration,
            "total_duration": total_duration,
            "request_id": request_id(),
        }
        if spec.emit:
            event.update({k: v for k, v in full_result.items() if k in spec.emit})
        emit(event)
        return full_result

    node.__name__ = spec.name
    return node
