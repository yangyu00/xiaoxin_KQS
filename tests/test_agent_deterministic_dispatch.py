"""确定性工具路由测试：action: call_tool 由分发器按工具表确定性执行。"""
from __future__ import annotations

import asyncio
import json
import unittest

from app.agents.dispatch import normalize_actions, run_actions
from app.domain.rule_conditions import check_match, parse_condition


class TestNormalizeActions(unittest.TestCase):
    def test_single_dict(self):
        self.assertEqual(
            normalize_actions(
                {"tool_to_call": "get_zhice_info", "tool_parameters": {"api_code": "X"}}
            ),
            [{"tool_to_call": "get_zhice_info", "parameters": {"api_code": "X"}}],
        )

    def test_parameters_alias_and_list_extension(self):
        actions = [
            {"tool_to_call": "get_zhice_info", "parameters": {"api_code": "A"}},
            {"tool_to_call": "get_nengkai_info", "tool_parameters": {"api_name": "balance"}},
        ]
        self.assertEqual(len(normalize_actions(actions)), 2)
        self.assertEqual(normalize_actions(actions)[1]["parameters"], {"api_name": "balance"})

    def test_invalid_items_dropped(self):
        self.assertEqual(normalize_actions(None), [])
        self.assertEqual(normalize_actions([1, {}, {"tool_to_call": "x"}]), [])


class TestRunActions(unittest.TestCase):
    def setUp(self):
        self.monitors = []
        self.calls = []

        async def zhice(params, state):
            self.calls.append(("get_zhice_info", params, state.get("t")))
            return json.dumps({"code": 0, "data": params["api_code"]})

        async def nengkai(params, state):
            self.calls.append(("get_nengkai_info", params, state.get("t")))
            return "not-json-plain-text"

        self.handlers = {"get_zhice_info": zhice, "get_nengkai_info": nengkai}

    def _run(self, actions, state=None):
        return asyncio.run(run_actions(
            actions,
            state=state or {"t": "ctx"},
            handlers=self.handlers,
            emit_monitor=self.monitors.append,
        ))

    def test_result_is_merged_not_reinjected(self):
        result = self._run({"tool_to_call": "get_zhice_info", "tool_parameters": {"api_code": "X"}})
        self.assertEqual(result, {"code": 0, "data": "X"})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][2], "ctx")
        self.assertEqual(len(self.monitors), 1)
        monitor = self.monitors[0]
        self.assertEqual(monitor["type"], "tool_monitor")
        self.assertEqual(monitor["tool_name"], "get_zhice_info")
        self.assertEqual(monitor["input_args"], {"api_code": "X"})
        self.assertEqual(monitor["response_data"], {"code": 0, "data": "X"})
        self.assertIn("duration_ms", monitor)

    def test_multiple_actions_run_in_order_as_array(self):
        actions = [
            {"tool_to_call": "get_zhice_info", "tool_parameters": {"api_code": "A"}},
            {"tool_to_call": "get_nengkai_info", "tool_parameters": {"api_name": "balance"}},
        ]
        result = self._run(actions)
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)
        self.assertEqual([c[0] for c in self.calls], ["get_zhice_info", "get_nengkai_info"])
        self.assertEqual(len(self.monitors), 2)
        self.assertEqual(self.monitors[1]["response_data"], "not-json-plain-text")

    def test_unknown_tool_returns_structured_error(self):
        result = self._run({"tool_to_call": "nope", "tool_parameters": {}})
        self.assertEqual(result["code"], 1)
        self.assertIn("不支持", result["msg"])
        self.assertEqual(len(self.monitors), 1)

    def test_handler_exception_becomes_error_string(self):
        async def boom(params, state):
            raise RuntimeError("upstream down")

        result = asyncio.run(run_actions(
            {"tool_to_call": "boom", "tool_parameters": {}},
            state={},
            handlers={"boom": boom},
            emit_monitor=self.monitors.append,
        ))
        self.assertEqual(result["code"], 1)
        self.assertIn("upstream down", result["msg"])
        self.assertEqual(self.monitors[0]["tool_name"], "boom")

    def test_no_actions_returns_none_and_no_monitor(self):
        self.assertIsNone(self._run([]))
        self.assertEqual(self.monitors, [])


class TestKnowledgeConditionsStillApply(unittest.TestCase):
    def test_stop_and_pass_rules(self):
        self.assertTrue(check_match("欠费 停机", parse_condition("欠费、余额")))
        self.assertFalse(check_match("查询余额", parse_condition("欠费、停机")))
        self.assertTrue(check_match("欠费停机", parse_condition("(欠费,停机)")))
        self.assertFalse(check_match("欠费", parse_condition("(欠费,停机)")))


if __name__ == "__main__":
    unittest.main()
