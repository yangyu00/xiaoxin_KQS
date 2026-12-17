"""multi_api 分支的唯一事件翻译点，冻结 /ask 的 SSE 契约。

融合前该职责散在 app/services/multi_api.py 的 generate_answer 里（HTTP 边界 +
协议翻译）。融合后 agent 在节点内产出 (mode, chunk)，全部交由本适配器翻成
/ask 既有事件形状，不得新增事件类型、不得改写 current_node。

本模块零第三方依赖，便于契约测试独立运行。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.core.tracing import request_id

CURRENT_NODE = "multi_api"
# 与原 MultiAPIService 的 redirection 白名单完全一致（含顺序）
REDIRECTION_KEYWORDS = ("账单", "流量", "家庭宽带", "余额溯源")

Writer = Callable[[dict[str, Any]], None]


class EventAdapter:
    """消费 agent 的 astream 产出，累积节点返回 patch 所需的三个字段。"""

    def __init__(self, writer: Writer) -> None:
        self._writer = writer
        self.full_response = ""
        self.tool_duration = 0.0
        self.form_table: dict[str, Any] | None = None
        self.needs_redirection = False
        self.redirection_uri = ""

    # ---- 事件构造 ----
    def _emit(self, event: dict[str, Any]) -> None:
        self._writer(event)

    def emit_answer_chunk(self, content: Any) -> None:
        text = str(content)
        self._emit({
            "type": "answer_chunk",
            "current_node": CURRENT_NODE,
            "content": text,
            "request_id": request_id(),
        })

    def emit_logs(self, content: Any) -> None:
        self._emit({
            "type": "logs",
            "current_node": CURRENT_NODE,
            "content": content,
            "request_id": request_id(),
        })

    # ---- 主入口 ----
    def consume(self, mode: str, chunk: Any) -> bool:
        """返回 True 继续消费，False 表示命中 redirection 需要 break。"""
        if mode == "messages":
            token, _metadata = chunk
            content = getattr(token, "content", None)
            # 只认 AIMessageChunk 的 token；duck typing 保持零第三方依赖
            if content and type(token).__name__ == "AIMessageChunk":
                text = content if isinstance(content, str) else str(content)
                self.full_response += text
                self.emit_answer_chunk(text)
            return True

        if mode != "custom" or not isinstance(chunk, dict):
            return True

        event_type = chunk.get("type", "")
        content = chunk.get("content")

        if event_type in ("messages", "warning", "error"):
            # 与融合前一致：messages 累加进 final_answer，warning / error 只发内容；
            # error 同时由 make_node 的 logger 记录业务日志。
            text = "" if content is None else str(content)
            if event_type != "warning":
                self.full_response += text
            self.emit_answer_chunk(text)

        elif event_type == "logs":
            self.emit_logs(content)

        elif event_type == "tool_monitor":
            try:
                self.tool_duration += float(chunk.get("duration_ms", 0.0)) / 1000
            except (TypeError, ValueError):
                pass
            self.emit_logs(chunk)

        elif event_type == "formTable":
            self.form_table = chunk

        elif event_type == "redirection":
            self.emit_logs(chunk)
            agent_name = str((chunk.get("input_args") or {}).get("agent_name", ""))
            for keyword in REDIRECTION_KEYWORDS:
                if keyword in agent_name:
                    self.redirection_uri = keyword
                    break
            if self.redirection_uri:
                self.needs_redirection = True
            return False

        return True

    def finish(self) -> None:
        """流结束后按融合前时序发射 formTable。"""
        if self.form_table is not None:
            self._emit(self.form_table)

    def patch(self) -> dict[str, Any]:
        return {
            "final_answer": self.full_response,
            "needs_redirection": self.needs_redirection,
            "redirection_uri": self.redirection_uri,
        }
