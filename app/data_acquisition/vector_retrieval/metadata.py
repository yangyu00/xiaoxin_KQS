"""QA 条目 metadata 的统一解析（A 侧数据契约）。

合并原 ``app/services/metadata_utils.py`` 与 ``InfoQueryService._extract_full_code``；
甲方接口模块（B 侧）只依赖本模块解析出的接口编码，不直接读取 metadata 原文。
"""
from typing import Dict, Optional, Tuple, Any


def extract_redirection(qa: Dict) -> Tuple[bool, Optional[str]]:
    """从 QA 条目的 metadata 中提取跳转信息。"""
    jump_target = qa.get("metadata", {}).get("跳转")
    if jump_target:
        return True, jump_target
    return False, None


def extract_multi_api(qa: Dict) -> bool:
    """判断 QA 条目的 metadata 是否含「多接口」键，返回 bool。"""
    is_multi_api = qa.get("metadata", {}).get("多接口", None)
    if is_multi_api is not None:
        return True
    return False


def needs_info_query(qa: Dict) -> bool:
    """metadata 含非空的「查询sql/接口」时，需要进入 info_query 节点查业务数据。"""
    return bool(qa.get("metadata", {}).get("查询sql/接口"))


def extract_full_code(metadata: Dict[str, Any]) -> Optional[str]:
    """从 metadata 中提取 '接口-XXXX' 或 '能开-XXXX' 格式的完整标识。

    - 「查询sql/接口」以前缀 ``接口-`` / ``能开-`` 开头：原样返回，如 ``接口-ABDDYC``。
    - 存在「多接口」键（值非 None）：返回 ``接口-多接口``，走外部多接口服务。
    - 其余返回 None，表示无需查询业务接口。
    """
    query_interface = metadata.get("查询sql/接口", "")
    if isinstance(query_interface, str):
        if query_interface.startswith("接口-") or query_interface.startswith("能开-"):
            return query_interface

    if metadata.get("多接口", None) is not None:
        return "接口-多接口"

    return None
