"""前端 ``formTable`` 展示策略的唯一决策点（零第三方依赖的纯函数）。

把散落在主生成链路、Agent 工具与取数编排里的三类口径收在一处：

- 接口编码归一化：``接口-XXX`` / ``能开-XXX`` → 纯码 ``XXX``；
- ``answerType`` 判定：哪些接口要发 formTable、发几号类型；
- 图表数据重整入口：委托 ``domain/zhice_params.chart_of``（唯一构造实现）。

事件形状仍由 ``core/stream_events.form_table_event`` 决定，SSE 契约不变。
"""
from __future__ import annotations

from typing import Any

from app.domain.zhice_params import chart_of

_YESY_ZJYEBD = "YESY_ZJYEBD"
_BAOYUEFEI = "baoyuefei"

_PREFIXES = ("接口-", "能开-")

# 纯码 -> formTable answerType；无展示需求的接口不在此表。
_FORM_TABLE_TYPES: dict[str, int] = {
    _YESY_ZJYEBD: 2,
    _BAOYUEFEI: 3,
}


def pure_code(api_code: str | None) -> str:
    """去掉 ``接口-`` / ``能开-`` 前缀，得到纯接口编码。"""
    code = str(api_code or "")
    for prefix in _PREFIXES:
        if code.startswith(prefix):
            return code[len(prefix):]
    return code


def form_table_type(api_code: str | None) -> int | None:
    """返回该接口应发的 ``answerType``；无展示需求返回 None。"""
    return _FORM_TABLE_TYPES.get(pure_code(api_code))


def chart_for(api_code: str | None, result: Any) -> dict[str, Any] | None:
    """按接口编码重整图表数据；无图表需求时返回 None。"""
    return chart_of(pure_code(api_code), result)


def display_content(api_code: str | None, ref_info: Any) -> Any:
    """主链路已经把 ref_info 重整过，这里只做「是否需要重整」的兜底。

    YESY_ZJYEBD 若传进来的还是原始上游 dict，则补一次图表重整；已经是
    ``{"charts": ...}`` 结构时原样返回，避免二次重整把图表结构破坏。
    """
    if form_table_type(api_code) == 2 and isinstance(ref_info, dict):
        if "charts" not in ref_info:
            chart = chart_for(api_code, ref_info)
            if chart is not None:
                return chart
    return ref_info
