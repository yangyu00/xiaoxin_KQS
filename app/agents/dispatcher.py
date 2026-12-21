"""EXEC Agent 的主备分发唯一入口。

把原先散在两处的切换决策收在一处：

- ``LLMService._execute`` 的 ``_delegate_to_fallback``（invoke_* 链路）；
- ``handlers.multi_api`` 的节点层 ``allows_probe()`` 只读预判。

本对象只负责「选哪张已编译的 agent 图」以及「首事件前失败时是否补切一次」，
不改变 ``(mode, chunk)`` 的形状，也不发射任何 SSE 事件；事件翻译仍由
``EventAdapter`` 独占，``patch()`` 仍返回原来的三个字段。

``choose()`` 保持与改造前节点层表达式逐字等价的语义（只读预判，不占用半开
名额）；新增的「首事件前失败补切」由 ``CallPolicy.allow_agent_fallback_on_first_error``
控制，默认关闭，关闭时行为与改造前完全一致。
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from loguru import logger

from app.core.tracing import request_id
from app.infrastructure.llm.policy import CallPolicy


class AgentDispatcher:
    def __init__(
        self,
        *,
        exec_llm: Any,
        runner: Any,
        policy: CallPolicy | None = None,
    ) -> None:
        self._exec_llm = exec_llm
        self._runner = runner
        self._policy = policy or CallPolicy()

    @classmethod
    def bind(cls, exec_llm: Any, runner: Any) -> AgentDispatcher:
        """从已有装配对象绑定（用于未显式注入 dispatcher 的调用上下文）。"""
        return cls(exec_llm=exec_llm, runner=runner)

    @property
    def has_fallback(self) -> bool:
        return bool(getattr(self._runner, "has_fallback", False))

    def choose(self) -> bool:
        """只读预判「主端点当前能否放行」；绝不占用半开名额、不改熔断状态。"""
        return not self._exec_llm.breaker.allows_probe() and self.has_fallback

    def _log_switch(self, reason: str) -> None:
        fallback = getattr(self._exec_llm, "fallback", None)
        logger.warning(
            "LLM 主端点{}，切换备用端点 | 请求ID={} | 主模型={} | 备用模型={}",
            reason,
            request_id(),
            getattr(self._exec_llm, "_model", ""),
            getattr(fallback, "_model", ""),
        )

    async def astream(
        self, agent_input: dict[str, Any]
    ) -> AsyncIterator[tuple[str, Any]]:
        use_fallback = self.choose()
        if use_fallback:
            self._log_switch("熔断")

        started = False
        try:
            async for mode, chunk in self._runner.astream(
                agent_input, use_fallback=use_fallback
            ):
                started = True
                yield mode, chunk
        except Exception:
            # 只在一个 (mode, chunk) 都还没产出时允许补切，避免备用链路
            # 把已推出的 answer_chunk / logs 再发一遍，改变 SSE 输出。
            if (
                not started
                and not use_fallback
                and self._policy.allow_agent_fallback_on_first_error
                and self.has_fallback
            ):
                self._log_switch("首事件前失败")
                async for mode, chunk in self._runner.astream(
                    agent_input, use_fallback=True
                ):
                    yield mode, chunk
            else:
                raise
