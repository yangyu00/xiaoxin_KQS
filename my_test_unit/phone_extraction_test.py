"""手机号提取修复回归测试。

不依赖项目运行依赖（loguru / redis / llm client 等），可直接执行：
    python my_test_unit/phone_extraction_test.py
"""
import importlib.util
from pathlib import Path

UTIL_PATH = Path(__file__).resolve().parents[1] / "app" / "utils" / "phone_utils.py"
_spec = importlib.util.spec_from_file_location("phone_utils", UTIL_PATH)
pu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pu)


def expect(actual, wanted, label):
    if actual != wanted:
        raise AssertionError(f"{label}: 期望 {wanted!r}，实际 {actual!r}")


# 1. 合法号码：常规 11 位 + 12 位区号号码
for p in [
    "15020868271", "18866170799", "13900001111",
    "531000716709", "999123456789", "530000000001",
    "634123456789", "635999999999", " 531000716709 ",
]:
    expect(pu.is_valid_phone(p), True, f"合法号码 {p}")

# 2. 非法号码：位数不足/超长/区号不在白名单/含非数字/客服热线/非字符串
for p in [
    "53100071670", "5310007167090", "541000716709",
    "123456789012", "53100071670X", "10086", "", None, 531000716709,
]:
    expect(pu.is_valid_phone(p), False, f"非法号码 {p}")

# 3. 白名单口径（含"滨洲"等业务原值用字）
expect(len(pu.AREA_CODE_MAP), 18, "区号白名单数量")
expect(pu.AREA_CODE_MAP.get("543"), "滨洲", "543 含义保持业务原值")
expect(pu.AREA_CODE_MAP.get("999"), "全省", "999 含义保持业务原值")
expect(pu.AREA_CODE_MAP.get("634"), "济南", "634 含义保持业务原值")

# 4. 文本兜底提取：按出现顺序取第一个合法号码，且不截断长数字串
cases = [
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
for text, wanted in cases:
    expect(pu.extract_first_phone(text), wanted, f"兜底提取 {text}")

# 5. 提示词规则与代码共用同一份白名单
rule = pu.build_phone_extraction_rule()
for code, name in pu.AREA_CODE_MAP.items():
    expect(f"{code}={name}" in rule, True, f"规则含区号 {code}")
expect("541=" in rule, False, "规则不含白名单外区号 541")
expect("531000716709" in rule, True, "规则含 12 位示例")
expect("严禁截断成 11 位" in rule, True, "规则含禁止截断约束")

# 6. 模拟节点过滤：12 位号码能被选中并写入缓存
phone_list = ["531000716709", "15020868271"]
selected = next((p for p in phone_list if pu.is_valid_phone(p)), "")
expect(selected, "531000716709", "12 位号码通过节点校验")

print(f"全部通过：{6} 组检查，{len(pu.AREA_CODE_MAP)} 个区号白名单，{len(cases)} 个文本提取用例")
