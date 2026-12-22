"""知识元数据里的「关键匹配 / 停止匹配」条件规则解析（全仓唯一实现）。

A 侧规则过滤（``app/services/rule_match.py``）与 agent 侧知识条件判断
（``app/agents/tools/get_knowledge.py``）共用本模块，避免两套解析/匹配逻辑
对同一条 metadata 规则得出不同结论。

支持语法：
- 普通文本：清洗标点并转大写后做子串匹配
- /*正则*/：对原始用户问题做 re.search
- (A,B)：括号内为 AND 组
- 逗号 / 顿号：分隔多个 OR 项

本模块只用标准库，可独立单测。
"""
from __future__ import annotations

import re

Rule = dict[str, object]


def parse_condition(condition_str: str) -> list[Rule]:
    """把规则字符串解析成 [{type: text|regex|and, ...}] 列表。"""
    if not condition_str:
        return []

    result: list[Rule] = []
    i = 0
    length = len(condition_str)
    buffer = ""

    def flush_text_buffer() -> None:
        nonlocal buffer
        text = buffer.strip()
        if text:
            result.append({"type": "text", "value": text})
        buffer = ""

    while i < length:
        char = condition_str[i]
        next_char = condition_str[i + 1] if i + 1 < length else ""

        # 1. /*正则表达式*/
        if char == "/" and next_char == "*":
            flush_text_buffer()
            end_idx = condition_str.find("*/", i + 2)
            if end_idx != -1:
                result.append({"type": "regex", "value": condition_str[i + 2 : end_idx]})
                i = end_idx + 2
                continue
            buffer += char  # 未闭合，按普通文本处理，避免死循环
            i += 1
            continue

        # 2. (...) 组合逻辑 -> AND 组
        if char == "(":
            flush_text_buffer()
            depth = 1
            j = i + 1
            while j < length and depth > 0:
                if condition_str[j] == "(":
                    depth += 1
                elif condition_str[j] == ")":
                    depth -= 1
                j += 1
            # 未闭合时保留到末尾的全部字符，不吞掉最后一个字符
            inner = condition_str[i + 1 : j - 1] if depth == 0 else condition_str[i + 1 : j]
            and_group = parse_condition(inner)
            if and_group:
                result.append({"type": "and", "keywords": and_group})
            i = j
            continue

        # 3. 分隔符 -> OR
        if char in (",", "，", "、"):
            flush_text_buffer()
            i += 1
            continue

        if char != ")":
            buffer += char
        i += 1

    flush_text_buffer()
    return result


def clean_and_transform_text(text: str) -> str:
    """保留中英文数字与空白，并转大写。"""
    if not text:
        return ""
    return re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9\s]", "", text).upper()


def match_single_item(item: Rule, text: str) -> bool:
    """匹配单个规则项；非法正则按「不命中」处理，不把整条链路带崩。"""
    if item.get("type") == "text":
        return str(item.get("value") or "") in clean_and_transform_text(text)
    if item.get("type") == "regex":
        pattern = str(item.get("value") or "")
        try:
            return bool(re.search(pattern, text))
        except (re.error, TypeError):
            return False
    return False


def _matched_rule(text: str, rules: list[Rule | None]) -> Rule | None:
    """按判定顺序返回首个命中的规则项；未命中返回 None。

    ``check_match`` 与 ``matched_keyword`` 共用本函数，保证「是否命中」与
    「命中了哪个关键词」永远是同一个结论。
    """
    for rule in rules:
        if not rule:
            continue
        if rule.get("type") == "and":
            keywords = rule.get("keywords") or []
            if keywords and all(match_single_item(kw, text) for kw in keywords):
                return rule
        elif match_single_item(rule, text):
            return rule
    return None


def describe_rule(rule: Rule | None) -> str:
    """把规则项还原成可读文本：文本取原文、正则带 /*...*/、AND 组还原括号。"""
    if not rule:
        return ""
    rule_type = rule.get("type")
    if rule_type == "text":
        return str(rule.get("value") or "")
    if rule_type == "regex":
        return f"/*{rule.get('value') or ''}*/"
    if rule_type == "and":
        inner = ", ".join(describe_rule(kw) for kw in rule.get("keywords") or [])
        return f"({inner})"
    return ""


def matched_keyword(text: str, rules: list[Rule | None]) -> str:
    """返回首个命中条件的可读关键词；未命中返回空串。

    与 ``check_match`` 共用 ``_matched_rule``：任意一项命中即通过，AND 组
    要求组内全部命中（空组不算命中），命中描述与判定结果同源。
    """
    rule = _matched_rule(text, rules)
    if rule is None:
        return ""
    # 手写规则项理论上可能没有可读描述；命中时仍返回非空串，避免与 check_match 分歧。
    return describe_rule(rule) or repr(rule)


def check_match(text: str, rules: list[Rule | None]) -> bool:
    """任意一项命中即通过；AND 组要求组内全部命中（空组不算命中）。"""
    return _matched_rule(text, rules) is not None
