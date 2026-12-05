"""QA 条目 metadata 的共享解析逻辑。

qa_matching 与 stuff_matched_qa 原各有一份逐字相同的实现，统一收敛到此处。"""
from typing import Dict, Optional, Tuple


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
