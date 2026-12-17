"""条件规则解析单测（零第三方依赖；由 xiaoxin_KAS 迁入，import 路径改为 app.agents）。"""
import unittest

from app.agents.knowledge_rules import (
    check_match,
    clean_and_transform_text,
    match_single_item,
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


if __name__ == "__main__":
    unittest.main()
