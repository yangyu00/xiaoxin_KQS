"""智策接口入参归一化与图表策略：零第三方依赖的纯函数，便于单元测试。

由 xiaoxin_KAS/app/domain/zhice_params.py 迁入，并合流其 ZhiceService 的
余额趋势图转换逻辑（build_balance_chart），避免为图表再开一个服务层文件。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


def normalize_time_params(
    api_code: str, params: dict[str, Any], now: datetime | None = None
) -> dict[str, Any]:
    """按 api_code 修正起止时间；不修改入参，返回新字典。"""
    p = dict(params)
    current = now or datetime.now()

    if api_code == "YESY_ZJYEBD":
        # 余额变动：查截至 endtime 往前 30 天
        endtime = p.get("endtime") or current.strftime("%Y-%m-%d %H:%M:%S")
        try:
            dt = datetime.strptime(endtime, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            dt = current
        p["endtime"] = endtime
        p["starttime"] = (dt - timedelta(days=30)).strftime("%Y-%m-%d 00:00:00")

    elif api_code == "YYSY_QFBTJCX":
        # 欠费不停机：未给出合法 8 位停机时间时，起止时间必须为空
        time_tj = str(p.get("time_tj") or "")
        if len(time_tj) == 8 and time_tj.isdigit():
            try:
                dt = datetime.strptime(time_tj, "%Y%m%d")
                p["starttime"] = dt.strftime("%Y-%m-%d 00:00:00")
                p["endtime"] = dt.strftime("%Y-%m-%d 23:59:59")
            except ValueError:
                p["starttime"] = p["endtime"] = ""
        else:
            p["starttime"] = p["endtime"] = ""

    elif api_code == "YESY_JFBKJCX":
        # 缴费不开机：缴费时间非法时一并清空时间参数
        time_jf = str(p.get("time_jf") or "")
        if len(time_jf) == 8 and time_jf.isdigit():
            try:
                datetime.strptime(time_jf, "%Y%m%d")
            except ValueError:
                p["time_jf"] = p["starttime"] = p["endtime"] = ""
        else:
            p["time_jf"] = p["starttime"] = p["endtime"] = ""

    return p


def build_zhice_payload(
    api_code: str,
    params: dict[str, Any],
    *,
    staff_no: str = "00000000",
) -> dict[str, Any]:
    """构造智策上游请求体。

    prodid / prodname 的「显式传参优先、zc_query_parameter 兜底」已在工具层做完，
    这里只按传入的 params 取值，不再接第二份 fallback。
    """
    p = normalize_time_params(api_code, params)
    # time_tj 只用于推导 starttime/endtime，按上游契约不进 businessInfo；
    # time_jf 是上游字段，需要原样透传；prodname 与 ZCClient.query 口径一致，全量下发。
    business_info = {
        "operid": p.get("operid") or "",
        "servnumber": p.get("servnumber") or "",
        "region": p.get("region") or "999",
        "starttime": p.get("starttime") or "",
        "endtime": p.get("endtime") or "",
        "time_jf": p.get("time_jf") or "",
        "prodid": p.get("prodid") or "",
        "prodname": p.get("prodname") or "",
        "errinfo": p.get("errinfo") or "",
        "inv_id": p.get("inv_id") or "",
        "cycle": p.get("cycle") or "",
    }
    return {"staffNo": staff_no, "apiCode": api_code, "businessInfo": business_info}


def build_balance_chart(result: Any) -> dict[str, Any]:
    """YESY_ZJYEBD：把余额变动列表重整成前端图表结构。"""
    chart: dict[str, Any] = {
        "charts": {
            "name": "余额趋势变化图",
            "maxValue": None,
            "x": [],
            "y": [{"name": "余额", "data": []}],
        },
        "api_data": {},
    }
    if not isinstance(result, dict):
        return chart

    change_balance_list = result.get("CHANGE_BALANCE") or []
    if isinstance(change_balance_list, list):
        for row in change_balance_list:
            if not isinstance(row, dict):
                continue
            chart["charts"]["x"].append(row.get("日期"))
            chart["charts"]["y"][0]["data"].append(row.get("期初余额"))
        chart["api_data"]["CHANGE_BALANCE"] = change_balance_list
    return chart


def chart_of(api_code: str, result: Any) -> dict[str, Any] | None:
    """按 api_code 返回图表数据；无图表需求时返回 None。"""
    if api_code == "YESY_ZJYEBD":
        return build_balance_chart(result)
    return None
