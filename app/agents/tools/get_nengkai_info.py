"""get_nengkai_info：能开余额 / 包月费查询，图表事件由工具直接写出。

impl 与 @tool 薄壳分离，供确定性分发直接调用。
"""
from __future__ import annotations

from typing import Annotated, Any

from langchain.tools import tool
from langgraph.config import get_stream_writer
from langgraph.prebuilt import InjectedState
from loguru import logger
from pydantic import BaseModel, Field

from app.agents.tools._json import dumps
from app.core import clock
from app.core.stream_events import form_table_event
from app.data_acquisition.party_interfaces.nengkai.display import extract_busiinfos, to_display
from app.domain.display_policy import form_table_type


class NengkaiQueryArgs(BaseModel):
    api_name: str = Field(..., description="能开接口名称：balance / baoyuefei")


async def get_nengkai_info_impl(params: dict[str, Any], state: dict[str, Any]) -> str:
    """确定性实现：复用 NKClient.query。"""
    from app.agents.gateway import AgentGateway

    gateway: AgentGateway = state["gateway"]
    api_name = str(params.get("api_name") or "")
    nk_params = state.get("nk_query_parameter") or {}
    tel = str(nk_params.get("TELNUM") or "")
    if not tel:
        return dumps({"code": 1, "msg": "缺少必要的 手机号 查询参数"})
    if api_name not in ("balance", "baoyuefei"):
        return dumps({"code": 1, "msg": f"不支持的能开接口名称：{api_name}"})

    try:
        query_params = dict(nk_params)
        if api_name == "baoyuefei":
            query_params["CYCLE"] = str(
                nk_params.get("CYCLE")
                or clock.now().replace(day=1).strftime("%Y%m%d")
            )
        result = await gateway.query_nengkai(api_name, query_params)
        if not result.get("success"):
            return dumps({
                "code": 1,
                "msg": f"调用 get_nengkai_info 工具获取数据失败：{result.get('error')}",
            })
        data = result.get("data")
        if api_name == "baoyuefei":
            # NKClient 返回的是 BUSIINFOS 列表
            items = extract_busiinfos({"result": {"BUSIINFOS": data}})
            answer_type = form_table_type(f"能开-{api_name}")
            if answer_type is not None:
                get_stream_writer()(form_table_event(answer_type, items))
            return dumps({"code": 0, "msg": "success", "data": to_display(items)})
        return dumps({"code": 0, "msg": "success", "data": data})
    except Exception as exc:  # noqa: BLE001
        logger.exception("调用 get_nengkai_info 工具失败 api_name={}", api_name)
        return dumps({"code": 1, "msg": f"调用 get_nengkai_info 工具获取数据失败：{exc}"})


@tool(args_schema=NengkaiQueryArgs)
async def get_nengkai_info(api_name: str, state: Annotated[dict, InjectedState]) -> str:
    """调用能开 API 接口查询用户具体数据。api_name 为 balance 或 baoyuefei。"""
    return await get_nengkai_info_impl({"api_name": api_name}, state)
