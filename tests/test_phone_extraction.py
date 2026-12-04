"""号码识别回归测试：纯标准库，覆盖合法/非法号码、文本兜底与提示词口径一致性。"""
from __future__ import annotations

import pytest

from app.infrastructure.phone import (
    AREA_CODE_MAP,
    build_phone_extraction_rule,
    extract_first_phone,
    is_valid_phone,
)

VALID_PHONES = [
    "15020868271", "18866170799", "13900001111",
    "531000716709", "999123456789", "530000000001",
    "634123456789", "635999999999", " 531000716709 ",
]

INVALID_PHONES = [
    "53100071670", "5310007167090", "541000716709",
    "123456789012", "53100071670X", "10086", "", None, 531000716709,
]

EXTRACTION_CASES = [
    ("请查询 531000716709 的包月量", "531000716709"),
    ("531000716709 客户咨询包月量", "531000716709"),
    ("15020868271 和 531000716709 分别查余额", "15020868271"),
    ("531000716709 和 15020868271 分别查余额", "531000716709"),
    ("号码999123456789为什么停机", "999123456789"),
    ("5310007167090", ""),
    ("1531000716709", ""),
    ("0531000716709", ""),
    ("53100071670915020868271", ""),
    ("531-000716709", ""),
    ("客户咨询某业务", ""),
]


@pytest.mark.parametrize("phone", VALID_PHONES)
def test_valid_phone(phone):
    assert is_valid_phone(phone) is True


@pytest.mark.parametrize("phone", INVALID_PHONES)
def test_invalid_phone(phone):
    assert is_valid_phone(phone) is False


@pytest.mark.parametrize("text,expected", EXTRACTION_CASES)
def test_extract_first_phone(text, expected):
    assert extract_first_phone(text) == expected


def test_area_code_whitelist_keeps_business_values():
    assert len(AREA_CODE_MAP) == 18
    assert AREA_CODE_MAP["543"] == "滨洲"
    assert AREA_CODE_MAP["999"] == "全省"
    assert AREA_CODE_MAP["634"] == "济南"


def test_prompt_rule_shares_the_same_whitelist():
    rule = build_phone_extraction_rule()
    for code, name in AREA_CODE_MAP.items():
        assert f"{code}={name}" in rule
    assert "541=" not in rule
    assert "531000716709" in rule
    assert "严禁截断成 11 位" in rule


def test_twelve_digit_phone_passes_node_filter():
    selected = next((p for p in ["531000716709", "15020868271"] if is_valid_phone(p)), "")
    assert selected == "531000716709"
