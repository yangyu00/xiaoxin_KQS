"""号码识别工具：11 位手机号 + 12 位区号号码（3 位区号 + 9 位数字）。

区号白名单为业务口径，代码校验与预处理提示词共用同一份定义，避免两处漂移。
"""
import re
from typing import Dict, Optional

# 3 位区号 -> 地市含义（按业务给定值原样保留，勿自行订正用字）
AREA_CODE_MAP: Dict[str, str] = {
    "999": "全省",
    "531": "济南",
    "532": "青岛",
    "533": "淄博",
    "534": "德州",
    "535": "烟台",
    "536": "潍坊",
    "537": "济宁",
    "538": "泰安",
    "539": "临沂",
    "530": "菏泽",
    "543": "滨洲",
    "546": "东营",
    "631": "威海",
    "632": "枣庄",
    "633": "日照",
    "634": "济南",
    "635": "聊城",
}

# 11 位中国大陆手机号
MOBILE_RE = r"1[3-9]\d{9}"
# 12 位区号号码：白名单区号 + 9 位数字
AREA_CODES_ALT = "|".join(re.escape(code) for code in AREA_CODE_MAP)
SPECIAL_RE = rf"(?:{AREA_CODES_ALT})\d{{9}}"

# 从连续文本中查找：前后都不能再紧邻数字，避免把长数字串截断成"看似合法"的号码
FIND_PHONE_RE = re.compile(rf"(?<!\d)(?:{SPECIAL_RE}|{MOBILE_RE})(?!\d)")
# 整串校验
VALID_PHONE_RE = re.compile(rf"^(?:{SPECIAL_RE}|{MOBILE_RE})$")


def is_valid_phone(phone: Optional[str]) -> bool:
    """校验是否为合规号码：11 位手机号，或 12 位区号号码（白名单区号 + 9 位数字）。"""
    if not isinstance(phone, str):
        return False
    return bool(VALID_PHONE_RE.match(phone.strip()))


def extract_first_phone(text: str) -> str:
    """按出现顺序提取文本中第一个合法号码（11 位或 12 位）；未找到返回空字符串。

    带数字边界，保证 12 位区号号码不会被截成 11 位，更长的数字串也不会被误判为号码。
    """
    if not isinstance(text, str):
        return ""
    match = FIND_PHONE_RE.search(text)
    return match.group() if match else ""


def build_phone_extraction_rule() -> str:
    """生成给大模型预处理提示词使用的号码抽取规则（与代码共用同一份区号白名单）。"""
    codes = "、".join(f"{code}={name}" for code, name in AREA_CODE_MAP.items())
    return (
        "   - **12 位区号号码（必须整体识别）**：由 3 位区号 + 紧跟的 9 位数字组成，"
        "共 12 位连续数字，例如 531000716709（531 + 000716709）。\n"
        f"     合法区号仅限以下白名单（区号=含义）：{codes}。\n"
        "     - 前 3 位必须是白名单区号之一，后 9 位为任意数字；整串写入 \"phone\" 列表，"
        "**严禁截断成 11 位、严禁丢弃区号、严禁拆成两段**。\n"
        "     - 前后若还紧邻其他数字，则不是合法号码，不要提取；客服热线（如 10086）同样不视为 phone。\n"
    )
