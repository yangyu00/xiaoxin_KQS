"""条件规则解析单测（零第三方依赖；全仓唯一实现位于 app/domain/rule_conditions.py）。"""
import unittest

from app.domain.rule_conditions import (
    check_match,
    clean_and_transform_text,
    describe_rule,
    match_single_item,
    matched_keyword,
    parse_condition,
)


class TestParseCondition(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(parse_condition(""), [])
        self.assertEqual(parse_condition(None), [])

    def test_or_separators(self):
        rules = parse_condition("欠费,停机、复机")
        self.assertEqual([r["type"] for r in rules], ["text", "text", "text"])
        self.assertEqual([r["value"] for r in rules], ["欠费", "停机", "复机"])

    def test_regex_block(self):
        rules = parse_condition("话费/*1[3-9]\\d{9}*/")
        self.assertEqual(rules[0], {"type": "text", "value": "话费"})
        self.assertEqual(rules[1], {"type": "regex", "value": r"1[3-9]\d{9}"})

    def test_and_group_with_nested_parentheses(self):
        rules = parse_condition("(欠费,/*\\d{8}*/)")
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["type"], "and")
        self.assertEqual([k["type"] for k in rules[0]["keywords"]], ["text", "regex"])

    def test_unclosed_regex_does_not_hang(self):
        rules = parse_condition("/*abc")
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["value"], "/*abc")


class TestMatch(unittest.TestCase):
    def test_clean_text(self):
        self.assertEqual(clean_and_transform_text("欠费，停机！abc"), "欠费停机ABC")

    def test_text_item_is_substring_match(self):
        self.assertTrue(match_single_item({"type": "text", "value": "欠费"}, "用户问：欠费？"))
        self.assertFalse(match_single_item({"type": "text", "value": "停机"}, "用户问：欠费？"))

    def test_regex_item(self):
        self.assertTrue(
            match_single_item({"type": "regex", "value": r"1[3-9]\d{9}"}, "号码15000000000")
        )
        self.assertFalse(match_single_item({"type": "regex", "value": "["}, "任意文本"))

    def test_check_match_or_and_semantics(self):
        self.assertTrue(check_match("欠费 停机", parse_condition("欠费、余额")))
        self.assertFalse(check_match("查询余额", parse_condition("欠费、停机")))
        self.assertTrue(check_match("欠费停机", parse_condition("(欠费,停机)")))
        self.assertFalse(check_match("欠费", parse_condition("(欠费,停机)")))


class TestMatchedKeyword(unittest.TestCase):
    def test_describe_rule(self):
        self.assertEqual(describe_rule({"type": "text", "value": "欠费"}), "欠费")
        self.assertEqual(describe_rule({"type": "regex", "value": r"\d{8}"}), r"/*\d{8}*/")
        self.assertEqual(
            describe_rule({"type": "and", "keywords": [
                {"type": "text", "value": "欠费"},
                {"type": "regex", "value": r"\d{8}"},
            ]}),
            r"(欠费, /*\d{8}*/)",
        )
        self.assertEqual(describe_rule(None), "")

    def test_or_returns_first_matched_item(self):
        rules = parse_condition("欠费,停机、复机")
        self.assertEqual(matched_keyword("用户问：停机吗", rules), "停机")
        self.assertEqual(matched_keyword("用户问：无关问题", rules), "")

    def test_regex_and_and_group(self):
        self.assertEqual(
            matched_keyword("号码15000000000", parse_condition("/*1[3-9]\\d{9}*/")),
            r"/*1[3-9]\d{9}*/",
        )
        rules = parse_condition("(欠费,停机)")
        self.assertEqual(matched_keyword("欠费停机", rules), "(欠费, 停机)")
        self.assertEqual(matched_keyword("欠费", rules), "")

    def test_invalid_regex_and_empty_rules_do_not_match(self):
        self.assertEqual(matched_keyword("任意文本", parse_condition("/*[*/")), "")
        self.assertEqual(matched_keyword("任意文本", parse_condition("")), "")
        self.assertEqual(matched_keyword("任意文本", [{"type": "and", "keywords": []}]), "")

    def test_keyword_conclusion_is_identical_to_check_match(self):
        samples = (
            ("欠费,停机、复机", "用户问：停机吗"),
            ("(欠费,停机)", "欠费停机"),
            (r"/*1[3-9]\d{9}*/", "号码15000000000"),
            ("欠费、停机", "无关问题"),
            ("(欠费,停机)", "欠费"),
            ("/*[*/", "任意文本"),
        )
        for condition, text in samples:
            rules = parse_condition(condition)
            with self.subTest(condition=condition, text=text):
                self.assertEqual(bool(matched_keyword(text, rules)), check_match(text, rules))

    def test_empty_text_value_still_reports_a_keyword(self):
        # 手写规则项可能没有可读描述；命中时仍须返回非空串，与 check_match 同源。
        rules = [{"type": "text", "value": ""}]
        self.assertTrue(check_match("任意文本", rules))
        self.assertTrue(matched_keyword("任意文本", rules))


if __name__ == "__main__":
    unittest.main()
