"""决策依据上报工具的契约守护（零第三方依赖）。

验证三件事：工具进了 TOOLS 清单、提示词写了强制调用规则、原文经由既有
tool_monitor → EventAdapter → logs 链路回传且不污染 final_answer。
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

from app.agents.event_adapter import CURRENT_NODE, EventAdapter
from app.core.stream_events import tool_monitor_event
from app.core.tracing import bind_request_id, clear_request_id

ROOT = Path(__file__).resolve().parents[1]
TOOL_FILE = ROOT / "app" / "agents" / "tools" / "report_decision_basis.py"
TOOLS_INIT = ROOT / "app" / "agents" / "tools" / "__init__.py"
PROMPTS_FILE = ROOT / "app" / "agents" / "prompts.py"

QUOTE = "1、if 用户问题 like '请至少选择产品/优惠...所依赖的产品/优惠/档次[...]中的一个'"


class TestToolRegistration(unittest.TestCase):
    def test_tool_is_in_explicit_tools_list(self):
        source = TOOLS_INIT.read_text(encoding="utf-8")
        self.assertIn("report_decision_basis import report_decision_basis", source)
        tree = ast.parse(source)
        assign = next(
            n for n in tree.body
            if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "TOOLS" for t in n.targets
            )
        )
        self.assertEqual(
            [e.id for e in assign.value.elts],
            ["get_knowledge", "get_nengkai_info", "get_zhice_info", "invoke_agent", "report_decision_basis"],
        )

    def test_tool_does_not_emit_events_itself(self):
        """零新增事件：工具只提供入参，事件由 awrap_tool_call 统一发出。"""
        source = TOOL_FILE.read_text(encoding="utf-8")
        for forbidden in ("get_stream_writer", "tool_monitor_event", "logs_content_event"):
            self.assertNotIn(forbidden, source, f"工具不得自行发射事件：{forbidden}")

    def test_prompt_requires_report_before_advance(self):
        source = PROMPTS_FILE.read_text(encoding="utf-8")
        for required in (
            "report_decision_basis",
            "调用时机（强制，先调用再推进）",
            "单独调用",
            "逐字摘录",
            "main_sop",
            "get_knowledge",
            "tool_result",
            "依据锚定（前置）",
        ):
            self.assertIn(required, source, f"提示词缺少强制规则：{required}")


class TestBasisReachesLogs(unittest.TestCase):
    def setUp(self):
        bind_request_id("trace-rid")

    def tearDown(self):
        clear_request_id()

    def _monitor(self) -> dict:
        return tool_monitor_event(
            "report_decision_basis",
            {
                "source": "get_knowledge",
                "text": QUOTE,
                "next_action": "调用 get_knowledge(access_key=202607131443301513)",
                "access_key": "202607131443301513",
            },
            3.21,
            {"code": 0, "msg": "已上报本轮决策依据", "text_length": len(QUOTE)},
        )

    def test_monitor_shape_is_unchanged(self):
        self.assertEqual(
            set(self._monitor()),
            {"type", "tool_name", "input_args", "duration_ms", "response_data"},
        )

    def test_quote_is_emitted_as_logs_only(self):
        """完整链路：tool_monitor → EventAdapter → logs，原文在 content.input_args.text。"""
        events: list[dict] = []
        adapter = EventAdapter(events.append)
        self.assertTrue(adapter.consume("custom", self._monitor()))
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev["type"], "logs")
        self.assertEqual(ev["current_node"], CURRENT_NODE)
        self.assertEqual(ev["content"]["tool_name"], "report_decision_basis")
        self.assertEqual(ev["content"]["input_args"]["text"], QUOTE)
        self.assertEqual(ev["request_id"], "trace-rid")
        # 依据只做回传，不得变成给用户的答案
        self.assertEqual(adapter.full_response, "")
        self.assertEqual(adapter.patch()["final_answer"], "")

    def test_report_does_not_add_event_type(self):
        allowed = {
            "messages", "logs", "answer_chunk",
            "attachment_judge", "redirection", "formTable",
        }
        events: list[dict] = []
        adapter = EventAdapter(events.append)
        adapter.consume("custom", self._monitor())
        self.assertTrue({e["type"] for e in events} <= allowed)

    def test_report_does_not_hijack_redirection(self):
        """上报工具不应触发 redirection 的 break 语义。"""
        events: list[dict] = []
        adapter = EventAdapter(events.append)
        self.assertTrue(adapter.consume("custom", self._monitor()))
        self.assertFalse(adapter.needs_redirection)
        self.assertEqual(adapter.redirection_uri, "")


if __name__ == "__main__":
    unittest.main()
