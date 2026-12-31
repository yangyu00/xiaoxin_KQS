"""invoke_agent：由中间件的 aafter_model 拦截并 jump_to end，工具只回传智能体名称。"""
from __future__ import annotations

from typing import Literal

from langchain.tools import tool
from pydantic import BaseModel, Field

AgentName = Literal["账单智能体", "余额溯源智能体", "家庭宽带智能体"]


class InvokeAgentArgs(BaseModel):
    agent_name: AgentName = Field(..., description="智能体名称，必须是预定义的几种之一")


@tool(args_schema=InvokeAgentArgs)
async def invoke_agent(agent_name: AgentName) -> str:
    """调用指定智能体查询用户具体业务数据（仅限 SOP 明确指定的名称）。"""
    return agent_name
