"""Executor Agent 的自定义状态（由 xiaoxin_KAS/app/domain/state.py 精简而来）。

只保留 agent 子图需要的输入；gateway 由 runner 注入，不进 KQS 的 GraphState，
也不进任何 emit 白名单。
"""
from __future__ import annotations

from typing import Any

from langchain.agents import AgentState


class ExecutorCustomState(AgentState):
    user_query: str
    additional_info: str | None
    zc_query_parameter: dict[str, Any]
    nk_query_parameter: dict[str, Any]
    region_num: str | None
    main_sop: str
    sop_cache: dict[str, Any]
    gateway: Any
