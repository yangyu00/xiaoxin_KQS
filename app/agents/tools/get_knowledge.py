"""get_knowledge：按 ID 取动态 SOP，并确定性执行知识返回的 action: call_tool。

融合前 action 靠提示词约束模型自行调用；现在由 app.agents.dispatch 的
run_actions 顺序执行全部 action，结果并入 tool_result 字段返回，模型只需
基于结果生成回复。tool_monitor 事件形状与 awrap_tool_call 一致。
"""
from __future__ import annotations

from typing import Annotated, Any

from langchain.tools import tool
from langgraph.config import get_stream_writer
from langgraph.prebuilt import InjectedState
from loguru import logger
from pydantic import BaseModel, Field

from app.agents.dispatch import run_actions
from app.agents.knowledge_rules import check_match, parse_condition
from app.agents.tools._json import dumps
from app.agents.tools.get_nengkai_info import get_nengkai_info_impl
from app.agents.tools.get_zhice_info import get_zhice_info_impl


class KnowledgeQueryArgs(BaseModel):
    access_key: str = Field("", description="知识 id")


# 确定性分发的工具表：与 TOOLS 清单里的两个数据查询工具一一对应
_ACTION_HANDLERS = {
    "get_zhice_info": get_zhice_info_impl,
    "get_nengkai_info": get_nengkai_info_impl,
}


def _build_actions(query_interface: str) -> dict[str, Any] | None:
    """把 metadata 的「查询sql/接口」转成一条确定性 action。"""
    if query_interface.startswith("接口-"):
        return {
            "action": "call_tool",
            "tool_to_call": "get_zhice_info",
            "tool_parameters": {"api_code": query_interface.removeprefix("接口-")},
        }
    if query_interface.startswith("能开-"):
        return {
            "action": "call_tool",
            "tool_to_call": "get_nengkai_info",
            "tool_parameters": {"api_name": query_interface.removeprefix("能开-")},
        }
    return None


async def get_knowledge_impl(params: dict[str, Any], state: dict[str, Any]) -> str:
    """确定性实现：取知识 → 条件规则 → action 分发 → 返回带 tool_result 的 JSON。"""
    from app.agents.gateway import AgentGateway

    gateway: AgentGateway = state["gateway"]
    access_key = str(params.get("access_key") or "")
    user_query = state.get("user_query") or ""

    cached = (state.get("sop_cache") or {}).get(access_key)
    try:
        if cached is not None:
            logger.info("复用已取回的知识 access_key={}", access_key)
            qa_list = [cached]
        else:
            logger.info("正在调用知识查询接口 access_key={}", access_key)
            qa_list = await gateway.spec_query(
                ids=[access_key], region_num=state.get("region_num")
            )
        if not qa_list:
            return dumps({"code": 1, "msg": "未找到相关知识信息"})

        qa_item = qa_list[0]
        response_data: dict[str, Any] = {"knowledge": qa_item.get("answer") or ""}
        metadata = qa_item.get("metadata") or {}

        pass_condition_str = metadata.get("接口关键匹配") or ""
        stop_condition_str = metadata.get("接口停止匹配") or ""
        if pass_condition_str or stop_condition_str:
            if check_match(user_query, parse_condition(stop_condition_str)):
                return dumps(response_data)
            if pass_condition_str and not check_match(
                user_query, parse_condition(pass_condition_str)
            ):
                return dumps(response_data)

        action = _build_actions(str(metadata.get("查询sql/接口") or ""))
        if action is not None:
            response_data.update(action)
            # run_actions 接收单条或多条；结果写入 tool_result，不再回注给模型自由决定
            result = await run_actions(
                [action],
                state=state,
                handlers=_ACTION_HANDLERS,
                emit_monitor=get_stream_writer(),
            )
            if result is not None:
                response_data["tool_result"] = result
        return dumps(response_data)
    except Exception as exc:  # noqa: BLE001
        logger.exception("调用 get_knowledge 工具失败 access_key={}", access_key)
        return dumps({"code": 1, "msg": f"调用 get_knowledge 工具获取数据失败：{exc}"})


@tool(args_schema=KnowledgeQueryArgs)
async def get_knowledge(access_key: str, state: Annotated[dict, InjectedState]) -> str:
    """调用后端接口查询知识 id 对应的信息与下一步行动指令。"""
    return await get_knowledge_impl({"access_key": access_key}, state)
