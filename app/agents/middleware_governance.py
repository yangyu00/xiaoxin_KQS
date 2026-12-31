"""Agent 链路的治理中间件：LangChain 1.x 的一等模型调用拦截点。

- ``awrap_model_call`` 让 request / response **显式配对**，未成对回调的半开名额泄漏不会出现；
- SDK 重试关闭；重试、退避、异常分类由同一份 ``CallPolicy`` 执行，与
  ``LLMService.invoke_*`` 链路同源；
- 熔断切换经 ``ModelRequest.override(model=...)`` 在单次调用内完成，
  不换整张编译图，也不需要节点层的只读预判。

本中间件只做治理，**不构造也不改写任何 SSE 事件**；事件形状仍由
``ExecutorMiddleware`` 的四个 hook 与 ``EventAdapter`` 决定。
"""
from __future__ import annotations

import time
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from loguru import logger

from app.core.tracing import request_id
from app.infrastructure.llm.errors import CircuitOpenError
from app.infrastructure.llm.governance import CallGovernor, LogContext, estimate_tokens, usage_of
from app.infrastructure.llm.policy import CallPolicy


def _prompts(request: Any) -> list[str]:
    """把模型请求的消息展平成用于粗估 token 与失败上下文的字符串列表。"""
    parts: list[str] = []
    system = getattr(request, "system_message", None)
    if system is not None:
        content = getattr(system, "content", "")
        if content:
            parts.append(str(content))
    for message in getattr(request, "messages", None) or []:
        content = getattr(message, "content", "")
        parts.append(str(content) if content is not None else "")
    return parts


def _has_emitted(request: Any) -> bool:
    """agent 是否已经产出过模型输出（首事件前失败补切的判据）。"""
    state = getattr(request, "state", None) or {}
    for message in state.get("messages") or []:
        if type(message).__name__ == "AIMessage" and (
            getattr(message, "content", "") or getattr(message, "tool_calls", None)
        ):
            return True
    return False


class GovernanceMiddleware(AgentMiddleware):
    """``middleware=[GovernanceMiddleware(...), ExecutorMiddleware(...)]`` 的最外层。"""

    def __init__(
        self,
        *,
        governor: CallGovernor,
        policy: CallPolicy,
        fallback_governor: CallGovernor | None = None,
        fallback_model: Any = None,
    ) -> None:
        self.governor = governor
        self.policy = policy
        self.fallback_governor = fallback_governor
        self.fallback_model = fallback_model

    @property
    def has_fallback(self) -> bool:
        return self.fallback_model is not None and self.fallback_governor is not None

    @property
    def allow_fallback_on_first_error(self) -> bool:
        return self.policy.allow_agent_fallback_on_first_error

    def _log_switch(self, reason: str) -> None:
        logger.warning(
            "LLM 主端点{}，切换备用端点 | 请求ID={} | 主模型={} | 备用模型={}",
            reason, request_id(), self.governor.model,
            getattr(self.fallback_model, "model_name", ""),
        )

    def _context(self, governor: CallGovernor, parts: list[str]) -> LogContext:
        return LogContext(call_type=governor.label, user_input="\n".join(parts))

    async def _execute(self, request: Any, handler: Any,
                       governor: CallGovernor) -> Any:
        """一次模型调用的完整治理配对；返回值原样交还 agent。"""
        parts = _prompts(request)
        # 登记票据，使 /ready 的 agent_governance.stats() 反映真实在途调用。
        key = object()
        ticket = await governor.begin(
            estimate_tokens(parts), self._context(governor, parts),
            key=key, prompts=parts,
        )
        started = time.monotonic()
        try:
            response, attempts = await self.policy.run(
                lambda: handler(request),
                call_type=governor.label,
                system_prompt="",
                user_input="\n".join(parts),
                on_failure=governor.log_failure,
                on_retry=governor.on_retry,
            )
        except BaseException as exc:
            # CallPolicy.run 已通过 on_failure 写完整上下文日志。
            # 这里仍用 BaseException：取消/中断也必须成对释放名额与额度。
            await governor.fail(ticket, exc=exc, logged=True, key=key)
            raise
        await governor.succeed(
            ticket, usage=usage_of(response), attempt=attempts,
            duration_ms=(time.monotonic() - started) * 1000, key=key,
        )
        return response

    async def _call_fallback(self, request: Any, handler: Any) -> Any:
        assert self.fallback_governor is not None
        return await self._execute(
            request.override(model=self.fallback_model), handler,
            self.fallback_governor,
        )

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        if not self.has_fallback:
            return await self._execute(request, handler, self.governor)

        try:
            return await self._execute(request, handler, self.governor)
        except CircuitOpenError:
            # begin() 在熔断打开时快速失败且未占名额，直接切备用端点。
            self._log_switch("熔断")
            return await self._call_fallback(request, handler)
        except Exception:
            # 只在一个模型输出都还没产出时允许补切，避免备用链路把已推出的
            # answer_chunk / logs 再发一遍，改变 SSE 输出；取消/中断不走补切。
            if self.allow_fallback_on_first_error and not _has_emitted(request):
                self._log_switch("首事件前失败")
                return await self._call_fallback(request, handler)
            raise
