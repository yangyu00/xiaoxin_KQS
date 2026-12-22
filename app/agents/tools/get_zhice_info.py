"""get_zhice_info：智策中枢查询工具，图表事件由工具直接写出。

impl 与 @tool 薄壳分离：确定性分发（app.agents.dispatch）直接调 impl。
"""
from __future__ import annotations

from typing import Annotated, Any

from langchain.tools import tool
from langgraph.config import get_stream_writer
from langgraph.prebuilt import InjectedState
from loguru import logger
from pydantic import BaseModel, Field

from app.agents.tools._json import dumps
from app.core.stream_events import form_table_event
from app.domain.display_policy import chart_for, form_table_type


class ZhiceQueryArgs(BaseModel):
    api_code: str = Field(..., description="接口编码，apiCode")
    operid: str | None = Field("", description="工号")
    servnumber: str | None = Field("", description="服务号码，即用户手机号")
    region: str | None = Field("999", description="区域编码")
    starttime: str | None = Field("", description="查询开始时间")
    endtime: str | None = Field("", description="查询截至时间")
    time_tj: str | None = Field("", description="停机时间")
    time_jf: str | None = Field("", description="缴费时间")
    prodid: str | None = Field("", description="产品ID编码")
    prodname: str | None = Field("", description="产品名称")
    errinfo: str | None = Field("", description="自定义错误信息")
    inv_id: str | None = Field("", description="资源序号")
    cycle: str | None = Field("", description="账期日期")


_ZHICE_FIELDS = (
    "operid", "servnumber", "region", "starttime", "endtime", "time_tj",
    "time_jf", "prodid", "prodname", "errinfo", "inv_id", "cycle",
)


async def get_zhice_info_impl(params: dict[str, Any], state: dict[str, Any]) -> str:
    """确定性实现：参数组装 → KQS 客户端 → 图表事件 → 结果 JSON 串。"""
    from app.agents.gateway import AgentGateway

    gateway: AgentGateway = state["gateway"]
    api_code = str(params.get("api_code") or "")
    zc_params = state.get("zc_query_parameter") or {}
    merged: dict[str, Any] = {"api_code": api_code}
    for field in _ZHICE_FIELDS:
        # 显式传参优先，zc_query_parameter 兜底；prodid / prodname 的兜底只在此处做一次
        merged[field] = params.get(field) or zc_params.get(field) or ""

    try:
        result = await gateway.query_zhice(api_code, merged)
        logger.info("智策接口调用完成 api_code={}", api_code)
        if not result.get("success"):
            return dumps({
                "code": 1,
                "msg": f"调用 get_zhice_info 工具获取数据失败：{result.get('error')}",
            })
        data = result.get("data")
        chart = chart_for(api_code, data)
        answer_type = form_table_type(api_code)
        if chart is not None and answer_type is not None:
            get_stream_writer()(form_table_event(answer_type, chart))
        return dumps(data)
    except Exception as exc:  # noqa: BLE001
        logger.exception("调用 get_zhice_info 工具失败 api_code={}", api_code)
        return dumps({"code": 1, "msg": f"调用 get_zhice_info 工具获取数据失败：{exc}"})


@tool(args_schema=ZhiceQueryArgs)
async def get_zhice_info(
    api_code: str,
    operid: str,
    servnumber: str,
    region: str,
    starttime: str,
    endtime: str,
    time_tj: str,
    time_jf: str,
    prodid: str,
    prodname: str,
    errinfo: str,
    inv_id: str,
    cycle: str,
    state: Annotated[dict, InjectedState],
) -> str:
    """调用智策中枢 API 查询用户具体数据。"""
    params = {
        "api_code": api_code,
        "operid": operid,
        "servnumber": servnumber,
        "region": region,
        "starttime": starttime,
        "endtime": endtime,
        "time_tj": time_tj,
        "time_jf": time_jf,
        "prodid": prodid,
        "prodname": prodname,
        "errinfo": errinfo,
        "inv_id": inv_id,
        "cycle": cycle,
    }
    return await get_zhice_info_impl(params, state)
