"""LLM 调用基类：收敛 JSON / 文本两类调用的公共样板。"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.config import get_stream_writer
from loguru import logger

from app.core.settings import settings


class BaseLLMService:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        temperature: float = 0.1,
    ) -> None:
        self.log_llm = bool(settings.API_LLM_LOG)
        self.llm = ChatOpenAI(
            base_url=base_url,
            model=model,
            api_key=api_key,
            temperature=temperature,
            # 显式放进 model_kwargs，避免不同 langchain-openai 版本把它当非默认参数转移并告警
            model_kwargs={"stream_options": {"include_usage": True}},
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )

    @staticmethod
    async def _llm_log(system_prompt: str, user_input: str, response: Any) -> None:
        writer = get_stream_writer()
        writer("大模型输入:")
        writer(system_prompt)
        writer(user_input)
        writer("大模型输出:")
        writer(response.content.strip())

    async def _invoke_json(
        self,
        system_prompt: str,
        user_input: str,
        fallback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """调用模型并解析 JSON，自动剥离 markdown 代码块；失败返回 fallback。"""
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]
        response = await self.llm.ainvoke(messages)
        content = response.content.strip()

        if content.startswith("```"):
            parts = content.split("```")
            content = parts[1] if len(parts) > 1 else parts[0]
            content = content.lstrip("json").strip()

        if self.log_llm:
            await self._llm_log(system_prompt, user_input, response)

        try:
            return json.loads(content)
        except (json.JSONDecodeError, IndexError) as exc:
            logger.error("LLM 返回内容不是合法 JSON: {} | error={}", content, exc)
            return fallback or {}

    async def _invoke_text(self, system_prompt: str, user_input: str) -> str:
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]
        response = await self.llm.ainvoke(messages)
        if self.log_llm:
            await self._llm_log(system_prompt, user_input, response)
        return response.content.strip()
