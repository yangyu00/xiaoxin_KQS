"""包月费数据转换：单位换算与字段汉化，与 HTTP 调用解耦。

全仓唯一实现：普通分支的 answer_generation 与 agent 分支的
get_nengkai_info 共用本模块，避免同一份 BUSIINFOS 在两条链路上
被转换成不同的展示结构。
"""
from __future__ import annotations

from typing import Any

_VOLUME_KEYS = ("freeVolumn", "usageVolumn", "leftVolumn", "overVolumn")

_KEY_MAPPING = {
    "packageOID": "套餐ID",
    "packageName": "套餐名称",
    "packageDesc": "套餐描述",
    "prodType": "类型(产品包、产品、优惠)",
    "privList": "资费列表",
    "tariffPlanID": "资费政策ID",
    "freeType": "通讯类型",
    "attrType": "量的单位",
    "freeVolumn": "赠送的总量",
    "usageVolumn": "已经使用的量",
    "leftVolumn": "剩余量",
    "freeName": "资费政策名称",
    "subsType": "用户类型",
    "freeBeginTime": "此项目开始时间",
    "freeEndTime": "此项目失效时间",
    "overVolumn": "超出使用量",
    "includeOnceTarif": "是否包含叠加套餐",
    "unit": "量的单位",
    "usedRes": "已经使用的量",
}
_UNIT_MAPPING = {
    "1": "次数",
    "2": "时长(秒)",
    "3": "费用(分)",
    "4": "流量(KB)",
    "5": "流量(MB)",
    "6": "时长(小时)",
    # convert_units 会把秒→分钟(101) / MB→GB(102) 后的 attrType 写回，
    # 展示层必须能翻译这两个换算后的编码，否则前端只看到 "101"/"102"。
    "101": "时长(分钟)",
    "102": "流量(GB)",
}
_SUBS_TYPE_MAPPING = {
    "0": "默认",
    "1": "自有套餐",
    "2": "普通GPRS",
    "3": "随E行数据卡",
    "4": "G3上网本",
    "5": "不限量GPRS套餐用户",
}


def _scale(value: Any, divisor: float) -> Any:
    try:
        return str(round(float(value) / divisor, 2))
    except (TypeError, ValueError):
        return value


def convert_units(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """秒→分钟（attrType 2→101）、MB→GB（5→102），含共享成员用量。"""
    if not isinstance(data, list):
        return []
    for package in data:
        if not isinstance(package, dict):
            continue
        priv_list = package.get("privList") or []
        if not isinstance(priv_list, list):
            continue
        for priv in priv_list:
            if not isinstance(priv, dict):
                continue
            attr_type = priv.get("attrType")
            divisor = 60.0 if attr_type == "2" else 1024.0 if attr_type == "5" else None
            if divisor is None:
                continue
            priv["attrType"] = "101" if attr_type == "2" else "102"
            for key in _VOLUME_KEYS:
                if priv.get(key):
                    priv[key] = _scale(priv[key], divisor)
            for member in priv.get("shareinfoList") or []:
                if isinstance(member, dict) and member.get("usedRes"):
                    member["usedRes"] = _scale(member["usedRes"], divisor)
    return data


def rename_keys(data: Any) -> Any:
    if isinstance(data, dict):
        renamed: dict[str, Any] = {}
        for key, value in data.items():
            new_key = _KEY_MAPPING.get(key, key)
            if new_key == "量的单位":
                value = _UNIT_MAPPING.get(str(value), value)
            elif new_key == "用户类型":
                value = _SUBS_TYPE_MAPPING.get(str(value), value)
            elif new_key == "是否包含叠加套餐":
                value = "包含" if str(value) == "1" else "不包含"
            renamed[new_key] = rename_keys(value)
        return renamed
    if isinstance(data, list):
        return [rename_keys(item) for item in data]
    return data


def extract_busiinfos(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """从上游响应取出并转换 BUSIINFOS，结构异常时返回空列表。"""
    result = raw.get("result") if isinstance(raw, dict) else None
    items = result.get("BUSIINFOS") if isinstance(result, dict) else None
    return convert_units(items) if isinstance(items, list) else []


def to_display(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {f"项目{index}": rename_keys(item) for index, item in enumerate(items)}
