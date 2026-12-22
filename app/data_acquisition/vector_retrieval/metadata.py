"""QA 条目 metadata 的统一解析（A 侧数据契约）。

甲方接口模块（B 侧）只依赖本模块解析出的接口编码，不直接读取 metadata 原文。
"""
from typing import Any


def extract_redirection(qa: dict) -> tuple[bool, str | None]:
    """从 QA 条目的 metadata 中提取跳转信息。"""
    jump_target = qa.get("metadata", {}).get("跳转")
    if jump_target:
        return True, jump_target
    return False, None


def extract_multi_api(qa: dict) -> bool:
    """判断 QA 条目的 metadata 是否含「多接口」键，返回 bool。"""
    is_multi_api = qa.get("metadata", {}).get("多接口", None)
    if is_multi_api is not None:
        return True
    return False


def needs_info_query(qa: dict) -> bool:
    """metadata 含非空的「查询sql/接口」时，需要进入 info_query 节点查业务数据。"""
    return bool(qa.get("metadata", {}).get("查询sql/接口"))


def empty_match_flags() -> dict[str, Any]:
    """匹配未成立时的分支标志初值；键集合与 extract_match_flags 一致。"""
    return {
        "matched_qa": [],
        "needs_info_query": False,
        "needs_redirection": False,
        "redirection_uri": None,
        "is_multi_api": False,
    }


def extract_match_flags(qa: dict, index: int) -> dict[str, Any]:
    """按选中的 1-based 索引构造匹配分支标志（历史快捷路径与普通匹配共用）。

    ``stuff_matched_qa`` 与 ``qa_matching`` 曾各写一份「跳转 / 多接口 /
    是否需要查业务数据」的三连解析与 matched_qa 条目构造，新增标志需改两处；
    这里收成 metadata 契约的唯一实现，返回字典可直接作为节点 patch。
    """
    needs_redirection, redirection_uri = extract_redirection(qa)
    return {
        "matched_qa": [{"matched_index": index, "access_key": qa.get("access_key", "")}],
        "needs_info_query": needs_info_query(qa),
        "needs_redirection": needs_redirection,
        "redirection_uri": redirection_uri,
        "is_multi_api": extract_multi_api(qa),
    }


def extract_full_code(metadata: dict[str, Any]) -> str | None:
    """从 metadata 中提取 '接口-XXXX' 或 '能开-XXXX' 格式的完整标识。

    - 「查询sql/接口」以前缀 ``接口-`` / ``能开-`` 开头：原样返回，如 ``接口-ABDDYC``。
    - 存在「多接口」键（值非 None）：返回 ``接口-多接口``。
    - 其余返回 None，表示无需查询业务接口。
    """
    query_interface = metadata.get("查询sql/接口", "")
    if isinstance(query_interface, str):
        if query_interface.startswith("接口-") or query_interface.startswith("能开-"):
            return query_interface

    if metadata.get("多接口", None) is not None:
        return "接口-多接口"

    return None
