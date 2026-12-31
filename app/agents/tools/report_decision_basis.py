"""report_decision_basis：上报本轮决策所依据的 SOP / 召回知识原文片段。

工具本身**不写事件**：ExecutorMiddleware.awrap_tool_call 对每一次工具调用
统一发出 tool_monitor 事件（input_args 即本次入参），EventAdapter 再把它翻成
/ask 既有的 logs 事件。因此 ``text`` 通过复用 tool_monitor 链路原样回传，
不新增事件类型、不改 current_node、不碰 NodeSpec.emit 白名单。

impl 与 @tool 薄壳分离，与其余工具保持同一形状（见 test_tool_schema.py）。
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from langchain.tools import tool
from langgraph.prebuilt import InjectedState
from pydantic import BaseModel, Field

from app.agents.tools._json import dumps

BasisSource = Literal["main_sop", "get_knowledge", "tool_result"]


class ReportDecisionBasisArgs(BaseModel):
    source: BasisSource = Field(
        ...,
        description="文本来源：main_sop（初始 SOP）/ get_knowledge（召回知识 knowledge）/ tool_result（工具结果）",
    )
    text: str = Field(
        ...,
        description="决定本次推进的那一句或那一小段原文，必须逐字摘录，禁止改写、概括或拼接多段",
    )
    next_action: str = Field("", description="依据该文本即将执行的下一步动作")
    access_key: str = Field("", description="该文本所属知识 ID；来自初始 SOP 时留空")


async def report_decision_basis_impl(params: dict[str, Any], state: dict[str, Any]) -> str:
    """只返回轻量回执；原文回传由中间件统一发出的 tool_monitor 事件承载。

    回执不重复携带 ``text``，避免同一段长文本在 logs 里出现两次；
    ``input_args.text`` 已是完整原文。
    """
    text = str(params.get("text") or "")
    return dumps({
        "code": 0,
        "msg": "已上报本轮决策依据",
        "source": params.get("source"),
        "access_key": str(params.get("access_key") or ""),
        "next_action": str(params.get("next_action") or ""),
        "text_length": len(text),
    })


@tool(args_schema=ReportDecisionBasisArgs)
async def report_decision_basis(
    source: BasisSource,
    text: str,
    next_action: str,
    access_key: str,
    state: Annotated[dict, InjectedState],
) -> str:
    """上报本轮决策所依据的 SOP 或召回知识原文片段（逐字摘录，以 logs 形式回传）。"""
    return await report_decision_basis_impl({
        "source": source,
        "text": text,
        "next_action": next_action,
        "access_key": access_key,
    }, state)
