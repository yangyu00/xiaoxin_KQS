from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage
from typing import Dict, Any
import json

from langgraph.config import get_stream_writer

from app.core.config import config
from loguru import logger


class BaseLLMService:
    """LLM服务的基类，提供通用的调用方法。"""

    def __init__(self, base_url, model, api_key, temperature=0.1):
        self.log_llm = True if config.API_LLM_LOG else False
        self.llm = ChatOpenAI(
            base_url=base_url,
            model=model,
            api_key=api_key,
            temperature=temperature,
            stream_options={"include_usage": True},
            extra_body={
                "chat_template_kwargs": {
                    "enable_thinking": False
                }
            }
        )

    @staticmethod
    async def _llm_log(system_prompt, user_input, response):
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
            fallback: Dict[str, Any] = None
    ) -> Dict[str, Any]:

        """
        通用 JSON 响应调用方法。
        自动清理 markdown 代码块并尝试解析 JSON。
        若失败，返回 fallback（默认为 {}）。
        """
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_input)
        ]
        response = await self.llm.ainvoke(messages)
        content = response.content.strip()

        # 移除可能的 markdown 代码块包裹
        if content.startswith("```"):
            content = content.split("```")[1] if len(content.split("```")) > 1 else content.split("```")[0]
            content = content.lstrip("json").strip()

        if self.log_llm:
            await self._llm_log(system_prompt, user_input, response)

        try:
            return json.loads(content)
        except (json.JSONDecodeError, IndexError) as e:
            logger.error(f"JSON parsing failed for content: {content}. Error: {e}")
            return fallback or {}

    async def _invoke_text(
            self,
            system_prompt: str,
            user_input: str
    ) -> str:
        """通用纯文本响应调用方法。"""
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_input)
        ]
        response = await self.llm.ainvoke(messages)

        if self.log_llm:
            await self._llm_log(system_prompt, user_input, response)

        return response.content.strip()
