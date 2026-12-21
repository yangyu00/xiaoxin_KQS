"""Executor Agent 运行器：编译单张 agent 图并流式执行。

治理（熔断 / 配额 / 重试 / 备用端点）由 ``GovernanceMiddleware`` 在
``awrap_model_call`` 内完成，因此不再需要主备两张编译图、节点层分发器与
callback 重放；主备切换在单次模型调用内经 ``ModelRequest.override`` 完成。
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from langchain.agents import create_agent
from langgraph.graph.state import CompiledStateGraph

from app.agents.gateway import AgentGateway
from app.agents.middleware import ExecutorMiddleware
from app.agents.middleware_governance import GovernanceMiddleware
from app.agents.tools import TOOLS
from app.core import defaults
from app.core.settings import Settings
from app.infrastructure.llm.circuit_breaker import CircuitBreaker
from app.infrastructure.llm.client import LLMService
from app.infrastructure.llm.governance import CallGovernor
from app.infrastructure.llm.policy import CallPolicy
from app.infrastructure.llm.ratelimit import LLMRateLimiter


class ExecutorAgentRunner:
    def __init__(
        self,
        exec_llm: LLMService,
        gateway: AgentGateway,
        settings: Settings,
        *,
        governor: CallGovernor | None = None,
        fallback_governor: CallGovernor | None = None,
        policy: CallPolicy | None = None,
    ) -> None:
        self._settings = settings
        self._gateway = gateway
        cfg = settings.LLM_CALL
        self.governor = governor or CallGovernor(
            limiter=LLMRateLimiter(cfg.rpm, cfg.tpm, max_wait=cfg.rate_limit_max_wait),
            breaker=CircuitBreaker(
                failure_threshold=cfg.cb_failure_threshold,
                recovery_timeout=cfg.cb_recovery_timeout,
                half_open_max=cfg.cb_half_open_max,
            ),
            cfg=cfg, label="ANS_LLM",
        )
        self.policy = policy or CallPolicy(cfg)
        fallback = exec_llm.fallback
        self.fallback_model = None
        if fallback is not None:
            self.fallback_model = fallback.llm
            if self.fallback_model is not None and fallback_governor is None:
                fallback_governor = CallGovernor(
                    limiter=self.governor.limiter,
                    breaker=fallback.breaker,
                    cfg=cfg, label="ANS_LLM_FALLBACK",
                )
        self.fallback_governor = fallback_governor
        self.governance_middleware = GovernanceMiddleware(
            governor=self.governor,
            policy=self.policy,
            fallback_governor=self.fallback_governor,
            fallback_model=self.fallback_model,
        )
        # 主备切换在单次模型调用内完成，只编译一张 agent 图。
        self._agent: CompiledStateGraph = self._compile(exec_llm)

    def _compile(self, service: LLMService) -> CompiledStateGraph:
        # 模型对象恒为 LLMService.llm（SDK 重试已关闭）；重试与治理由
        # GovernanceMiddleware 的 CallPolicy.run / CallGovernor 承担。
        model = service.llm
        # GovernanceMiddleware 必须排在最前（first in list = outermost）。
        return create_agent(
            model=model,
            tools=TOOLS,
            middleware=[self.governance_middleware, ExecutorMiddleware(self._settings)],
        )

    @property
    def has_fallback(self) -> bool:
        return self.governance_middleware.has_fallback

    def build_agent_input(self, state: dict[str, Any]) -> dict[str, Any]:
        """从 KQS GraphState 现有 33 键构造 agent 输入，不新增 state 字段。

        main_sop / sop_cache 直接来自本轮检索结果；get_knowledge 命中同一
        access_key 时直接复用缓存，查其它 ID 才走 QUERY_KNOWLEDGE_BY_IDS_URL。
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
        self, agent_input: dict[str, Any]
    ) -> AsyncIterator[tuple[str, Any]]:
        # 子图与外层工作流各自显式给出递归上限，避免依赖框架默认值（默认 25 步）。
        async for mode, chunk in self._agent.astream(
            agent_input,
            stream_mode=["messages", "custom"],
            config={"recursion_limit": defaults.AGENT_RECURSION_LIMIT},
        ):
            yield mode, chunk
