"""Executor Agent 运行器：在 multi_api 节点内编译并流式执行 agent。

不引入第二张编译子图：KQS 的 make_node 统一计时 / emit / 异常兜底，
本运行器只负责「构造 agent 输入 + 产出 (mode, chunk)」。
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from langchain.agents import create_agent
from langgraph.graph.state import CompiledStateGraph

from app.agents.gateway import AgentGateway
from app.agents.middleware import ExecutorMiddleware
from app.agents.tools import TOOLS
from app.core.settings import Settings
from app.infrastructure.llm.client import LLMService


class ExecutorAgentRunner:
    def __init__(self, exec_llm: LLMService, gateway: AgentGateway, settings: Settings) -> None:
        self._settings = settings
        self._gateway = gateway
        self._agents: dict[bool, CompiledStateGraph] = {False: self._compile(exec_llm)}
        # 备用端点的 agent 启动时预编译一次，熔断切换时直接二选一
        if exec_llm.fallback is not None:
            self._agents[True] = self._compile(exec_llm.fallback)

    def _compile(self, service: LLMService) -> CompiledStateGraph:
        # agent_model() 与 LLMService.invoke_* 共用 CallPolicy 的构造口径；
        # 兼容只暴露 .llm 的既有装配对象（契约测试 / 独立调用）。
        model = service.agent_model() if hasattr(service, "agent_model") else service.llm
        return create_agent(
            model=model,
            tools=TOOLS,
            middleware=[ExecutorMiddleware(self._settings)],
        )

    @property
    def has_fallback(self) -> bool:
        return True in self._agents

    def build_agent_input(self, state: dict[str, Any]) -> dict[str, Any]:
        """从 KQS GraphState 现有 33 键构造 agent 输入，不新增 state 字段。

        main_sop / sop_cache 直接来自本轮检索结果，省掉 KAS integrate_info
        节点那次重复的按 ID 取 SOP 请求；get_knowledge 命中同一 access_key
        时直接复用缓存，查其它 ID 才走 QUERY_KNOWLEDGE_BY_IDS_URL。
        """
        matched = state.get("matched_qa") or []
        first: dict[str, Any] = (
            matched[0] if matched and isinstance(matched[0], dict) else {}
        )
        access_key = str(first.get("access_key") or state.get("access_key") or "")

        cache: dict[str, Any] = {}
        for qa in state.get("retrieved_qa") or []:
            key = str(qa.get("access_key") or "")
            if key:
                cache[key] = qa

        main_sop = ""
        cached = cache.get(access_key)
        if cached is not None:
            main_sop = str(cached.get("answer") or "")
        elif first.get("answer"):
            main_sop = str(first["answer"])

        return {
            "user_query": state.get("original_question") or "",
            "additional_info": state.get("additional_info"),
            "zc_query_parameter": state.get("zc_query_parameter") or {},
            "nk_query_parameter": state.get("nk_query_parameter") or {},
            "region_num": state.get("region_num"),
            "main_sop": main_sop,
            "sop_cache": cache,
            "gateway": self._gateway,
        }

    async def astream(
        self, agent_input: dict[str, Any], *, use_fallback: bool = False
    ) -> AsyncIterator[tuple[str, Any]]:
        agent = self._agents[use_fallback if use_fallback in self._agents else False]
        async for mode, chunk in agent.astream(
            agent_input, stream_mode=["messages", "custom"]
        ):
            yield mode, chunk
