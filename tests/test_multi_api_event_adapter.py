"""冻结 /ask 的 SSE 契约：EventAdapter 逐条事件映射测试（零第三方依赖）。"""
from __future__ import annotations

import unittest

from app.agents.event_adapter import CURRENT_NODE, EventAdapter
from app.core.tracing import bind_request_id, clear_request_id


class _Chunk:
    """模拟 langchain_core.messages.AIMessageChunk 的最小 duck type。"""

    __name__ = "AIMessageChunk"

    def __init__(self, content):
        self.content = content


# 让 type(token).__name__ == "AIMessageChunk" 成立
class AIMessageChunk(_Chunk):
    pass


class _Writer:
    def __init__(self):
        self.events = []

    def __call__(self, event):
        self.events.append(event)


class TestEventAdapter(unittest.TestCase):
    def setUp(self):
        bind_request_id("contract-test-id")
        self.writer = _Writer()
        self.adapter = EventAdapter(self.writer)

    def tearDown(self):
        clear_request_id()

    def _last(self):
        return self.writer.events[-1]

    def test_messages_token_becomes_answer_chunk(self):
        ok = self.adapter.consume("messages", (AIMessageChunk("结论先行"), {}))
        self.assertTrue(ok)
        ev = self._last()
        self.assertEqual(ev["type"], "answer_chunk")
        self.assertEqual(ev["current_node"], CURRENT_NODE)
        self.assertEqual(ev["content"], "结论先行")
        self.assertEqual(ev["request_id"], "contract-test-id")
        self.assertEqual(self.adapter.full_response, "结论先行")

    def test_non_ai_chunk_is_ignored(self):
        class Other:
            content = "tool text"

        self.adapter.consume("messages", (Other(), {}))
        self.assertEqual(self.writer.events, [])
        self.assertEqual(self.adapter.full_response, "")

    def test_custom_messages_warning_error(self):
        self.adapter.consume("custom", {"type": "messages", "content": "A"})
        # 与融合前一致：warning / error 只发内容，不累加进 final_answer；
        # 此处 custom messages 累加，error 也累加（原实现 error_msg 走 chunk 返回）
        self.adapter.consume("custom", {"type": "warning", "content": "W"})
        self.adapter.consume("custom", {"type": "error", "content": "E"})
        self.assertEqual([e["content"] for e in self.writer.events], ["A", "W", "E"])
        self.assertTrue(all(e["type"] == "answer_chunk" for e in self.writer.events))
        self.assertEqual(self.adapter.full_response, "AE")

    def test_logs_and_tool_monitor_become_logs(self):
        monitor = {
            "type": "tool_monitor",
            "tool_name": "get_zhice_info",
            "input_args": {"api_code": "X"},
            "duration_ms": 1500.0,
            "response_data": {"code": 0},
        }
        self.adapter.consume("custom", {"type": "logs", "content": "进入节点"})
        self.assertTrue(self.adapter.consume("custom", monitor))
        self.assertEqual([e["type"] for e in self.writer.events], ["logs", "logs"])
        self.assertEqual(self._last()["content"], monitor)
        self.assertAlmostEqual(self.adapter.tool_duration, 1.5)
        self.assertEqual(self._last()["request_id"], "contract-test-id")

    def test_form_table_emitted_at_finish_only_once(self):
        table = {"type": "formTable", "answerType": 3, "content": [{"a": 1}]}
        self.assertTrue(self.adapter.consume("custom", table))
        self.assertEqual(self.writer.events, [])  # 融合前也是在流末尾发
        self.adapter.finish()
        self.assertEqual(self.writer.events, [table])
        self.assertIs(self.adapter.form_table, table)

    def test_redirection_breaks_and_maps_keyword(self):
        for name, expected in (
            ("账单智能体", "账单"),
            ("余额溯源智能体", "余额溯源"),
            ("家庭宽带智能体", "家庭宽带"),
            ("查流量智能体", "流量"),
            ("未知智能体", ""),
        ):
            with self.subTest(name=name):
                w = _Writer()
                a = EventAdapter(w)
                ok = a.consume("custom", {
                    "type": "redirection",
                    "tool_name": "invoke_agent",
                    "input_args": {"agent_name": name},
                })
                self.assertFalse(ok)  # 命中即 break（融合前行为）
                self.assertEqual(w.events[0]["type"], "logs")
                self.assertEqual(a.redirection_uri, expected)
                self.assertEqual(a.needs_redirection, bool(expected))
                self.assertEqual(a.patch()["needs_redirection"], bool(expected))

    def test_patch_shape_is_exactly_three_fields(self):
        self.adapter.consume("messages", (AIMessageChunk("答"), {}))
        self.assertEqual(self.adapter.patch(), {
            "final_answer": "答",
            "needs_redirection": False,
            "redirection_uri": "",
        })

    def test_unknown_modes_and_chunks_are_noop(self):
        self.assertTrue(self.adapter.consume("updates", {"anything": 1}))
        self.assertTrue(self.adapter.consume("custom", "not-a-dict"))
        self.assertTrue(self.adapter.consume("custom", {"type": "unknown"}))
        self.assertEqual(self.writer.events, [])

    def test_event_type_set_stays_frozen(self):
        """对外只允许这 6 类；适配器不得产出新类型。"""
        allowed = {
            "messages", "logs", "answer_chunk",
            "attachment_judge", "redirection", "formTable",
        }
        self.adapter.consume("messages", (AIMessageChunk("A"), {}))
        self.adapter.consume("custom", {"type": "warning", "content": "W"})
        self.adapter.consume("custom", {"type": "tool_monitor", "duration_ms": 10})
        self.adapter.consume("custom", {"type": "formTable", "answerType": 2, "content": {}})
        self.adapter.consume("custom", {"type": "logs", "content": "L"})
        self.adapter.finish()
        emitted = {e["type"] for e in self.writer.events}
        self.assertTrue(emitted <= allowed, emitted)


if __name__ == "__main__":
    unittest.main()
