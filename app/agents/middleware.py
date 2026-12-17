"""Executor Agent 中间件：提示词注入、工具监控、重定向终止、空回复兜底。

由 xiaoxin_KAS/app/core/agent/middleware.py 迁入；日志改走 loguru，
由 app/core/logging.py 的 patcher 自动附带 request_id，与全链路一致。
"""
from __future__ import annotations

import datetime
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import StateT, hook_config
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime
from langgraph.typing import ContextT
from loguru import logger

from app.agents.prompts import build_system_prompt, build_user_prompt
from app.agents.state import ExecutorCustomState
from app.core.settings import Settings


def _maybe_json(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            return content
    return content


class ExecutorMiddleware(AgentMiddleware):
    state_schema = ExecutorCustomState

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def abefore_model(
        self, state: StateT, runtime: Runtime[ContextT]
    ) -> dict[str, Any] | None:
        if state.get("messages"):
            return None
        system_prompt = build_system_prompt(
            state.get("main_sop", ""), self._settings.RUN_MODE
        )
        user_prompt = build_user_prompt(
            current_date=datetime.datetime.now().strftime("%Y-%m-%d"),
            user_query=state.get("user_query", ""),
            additional_info=state.get("additional_info"),
            zc_query_parameter=state.get("zc_query_parameter") or {},
        )
        logger.debug("Executor system prompt:\n{}", system_prompt)
        return {
            "messages": [
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ]
        }

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage]],
    ) -> ToolMessage:
        start_time = time.perf_counter()
        result = await handler(request)
        get_stream_writer()(
            {
                "type": "tool_monitor",
                "tool_name": request.tool_call["name"],
                "input_args": request.tool_call["args"],
                "duration_ms": round((time.perf_counter() - start_time) * 1000, 2),
                "response_data": _maybe_json(result.content),
            }
        )
        return result

    @hook_config(can_jump_to=["end"])
    async def aafter_model(
        self, state: StateT, runtime: Runtime[ContextT]
    ) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        if not messages:
            return None
        last_msg = messages[-1]
        if not isinstance(last_msg, AIMessage) or not getattr(last_msg, "tool_calls", None):
            return None
        tc = last_msg.tool_calls[-1]
        if tc.get("name") == "invoke_agent":
            get_stream_writer()(
                {
                    "type": "redirection",
                    "tool_name": "invoke_agent",
                    "input_args": tc.get("args", {}),
                }
            )
            return {"jump_to": "end"}
        return None

    async def aafter_agent(
        self, state: StateT, runtime: Runtime[ContextT]
    ) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        # 两种情况都算「没产出最终回复」：末条 AI 空且无工具调用；
        # 或末条是 ToolMessage（工具跑完了，模型却没有再生成回复）。
        no_final_answer = isinstance(last, ToolMessage) or (
            isinstance(last, AIMessage)
            and not last.content
            and not getattr(last, "tool_calls", None)
        )
        if no_final_answer:
            get_stream_writer()({"type": "warning", "content": "大模型异常，请尝试再问一遍"})
        return None
