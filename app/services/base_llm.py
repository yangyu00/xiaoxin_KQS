"""LLM 调用基类：收敛 JSON / 文本两类调用的公共样板。

- 正常调用不再向 stream writer 推送「大模型输入 / 输出」调试信息（原 LLM 日志开关已删除）；
- LLM 无法正常返回（调用异常、返回内容不可解析、空响应）时，把完整上下文写入错误日志，
  包含 system_prompt、user_input、原始返回、模型与端点、异常堆栈；不记录 api_key。
- 失败行为保持不变：调用异常继续向上抛出，由各服务或 make_node 兜底；JSON 解析失败返回 fallback。
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from loguru import logger


class BaseLLMService:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        temperature: float = 0.1,
    ) -> None:
        # 仅保存排障所需的非敏感标识，供错误日志使用；api_key 不落盘、不写日志。
        self._model = model
        self._base_url = base_url
        self.llm = ChatOpenAI(
            base_url=base_url,
            model=model,
            api_key=api_key,
            temperature=temperature,
            model_kwargs={"stream_options": {"include_usage": True}},
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )

    def _log_failure(
        self,
        *,
        call_type: str,
        system_prompt: str,
        user_input: str,
        reason: str,
        raw_content: str | None = None,
        exc: BaseException | None = None,
    ) -> None:
        """LLM 无法正常返回时，把完整上下文写入错误日志（不含 api_key）。"""
        lines = [
            f"LLM 调用失败 | 类型={call_type} | 模型={self._model} | "
            f"端点={self._base_url} | 原因={reason}",
            "---- system_prompt ----",
            str(system_prompt),
            "---- user_input ----",
            str(user_input),
        ]
        if raw_content is not None:
            lines += ["---- 原始返回 ----", str(raw_content)]
        if exc is not None:
            lines.append(f"---- 异常 ----\n{type(exc).__name__}: {exc}")
        message = "\n".join(lines)

        if exc is not None:
            # 带异常堆栈，便于定位超时 / 鉴权 / 连接类问题
            logger.opt(exception=exc).error(message)
        else:
            logger.error(message)

    async def _invoke_json(
        self,
        system_prompt: str,
        user_input: str,
        fallback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """调用模型并解析 JSON，自动剥离 markdown 代码块；失败返回 fallback。"""
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]
        try:
            response = await self.llm.ainvoke(messages)
            content = response.content.strip()
        except Exception as exc:
            self._log_failure(
                call_type="invoke_json",
                system_prompt=system_prompt,
                user_input=user_input,
                reason="模型调用异常",
                exc=exc,
            )
            raise

        if content.startswith("```"):
            parts = content.split("```")
            content = parts[1] if len(parts) > 1 else parts[0]
            content = content.lstrip("json").strip()

        try:
            return json.loads(content)
        except (json.JSONDecodeError, IndexError) as exc:
            self._log_failure(
                call_type="invoke_json",
                system_prompt=system_prompt,
                user_input=user_input,
                reason="返回内容不是合法 JSON",
                raw_content=content,
                exc=exc,
            )
            return fallback or {}

    async def _invoke_text(self, system_prompt: str, user_input: str) -> str:
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]
        try:
            response = await self.llm.ainvoke(messages)
            content = response.content.strip()
        except Exception as exc:
            self._log_failure(
                call_type="invoke_text",
                system_prompt=system_prompt,
                user_input=user_input,
                reason="模型调用异常",
                exc=exc,
            )
            raise

        if not content:
            self._log_failure(
                call_type="invoke_text",
                system_prompt=system_prompt,
                user_input=user_input,
                reason="返回内容为空",
                raw_content=content,
            )
        return content
