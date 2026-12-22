"""审视整改回归：状态恢复白名单、单次成功日志、预算收敛、分支标志共用等。

覆盖的是「结构是否合理 / 代码是否冲突冗余 / 能否长久高效运行」相关的修复点，
不重复已有契约测试对 SSE 事件字节快照的断言。
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.infrastructure.llm.client as client_mod
import app.services.redirection as rd_mod
import app.services.skip_connection as sc_mod
from app.api import routes
from app.core import deadline as request_deadline
from app.core.llm_call_config import LLMCallConfig
from app.core.tracing import bind_request_id, clear_request_id
from app.data_acquisition.vector_retrieval.metadata import empty_match_flags, extract_match_flags
from app.domain.state import GraphState
from app.infrastructure.http import TimeoutPolicies
from app.infrastructure.llm.client import LLMService
from app.infrastructure.llm.policy import CallPolicy
from app.services.parameters import QueryParameterBuilder
from app.services.stuff_matched_qa import StuffMatchedQAService

# ---------- 历史状态恢复：只恢复 GraphState 声明过的键 ----------

def _history_logs() -> str:
    return json.dumps([
        {
            "type": "logs", "current_node": "rag_query", "request_id": "old-rid",
            "node_duration": 1.2, "total_duration": 3.4,
            "node_state": "processing", "output": "不该进状态",
            "retrieved_qa": [{"index": 1}], "final_answer": None, "error": None,
        },
        {
            "type": "logs", "current_node": "qa_match", "request_id": "old-rid",
            "matched_qa": [{"matched_index": 1}], "needs_info_query": True,
        },
        {"type": "messages", "current_node": "preprocess_query", "junk": 1},
    ], ensure_ascii=False)


def test_history_restore_only_restores_declared_state_keys():
    emitted: list[dict] = []

    async def _logs(*_a, **_k) -> str:
        return _history_logs()

    bind_request_id("cur-rid")
    try:
        with patch.object(sc_mod, "get_history_log", _logs), \
                patch.object(sc_mod, "get_stream_writer", return_value=emitted.append):
            got = asyncio.run(sc_mod.SkipConnectionService().handle_historical_state("talk-1"))
    finally:
        clear_request_id()

    assert set(got) <= set(GraphState.__annotations__)
    for meta in ("request_id", "node_state", "output", "node_duration", "total_duration",
                 "current_node", "final_answer", "error"):
        assert meta not in got
    assert got["retrieved_qa"] == [{"index": 1}]
    assert got["last_matched_qa"] == [{"matched_index": 1}]
    assert got["needs_info_query"] is True
    # 重发的是事件副本：耗时归零、rid 换成当前请求，不带上一次请求的标识
    assert emitted
    assert all(e["request_id"] == "cur-rid" for e in emitted)
    assert all(e["node_duration"] == 0 and e["total_duration"] == 0 for e in emitted)


@pytest.mark.parametrize("payload", ["not-json", "{}", '"a string"'])
def test_history_restore_rejects_malformed_logs(payload: str):
    async def _logs(*_a, **_k) -> str:
        return payload

    emitted: list[dict] = []
    with patch.object(sc_mod, "get_history_log", _logs), \
            patch.object(sc_mod, "get_stream_writer", return_value=emitted.append):
        got = asyncio.run(sc_mod.SkipConnectionService().handle_historical_state("talk-1"))
    assert got == {}
    assert emitted == []


def test_history_restore_rejects_bad_history_id():
    emitted: list[dict] = []
    with patch.object(sc_mod, "get_stream_writer", return_value=emitted.append):
        got = asyncio.run(sc_mod.SkipConnectionService().handle_historical_state("no-separator"))
    assert got == {}


# ---------- 非流式成功日志只打一次 ----------

class _Resp:
    content = '{"ok": 1}'


class _FakeLLM:
    async def ainvoke(self, messages):
        return _Resp()


class _CapLogger:
    def __init__(self) -> None:
        self.infos: list[tuple] = []

    def info(self, *args, **_kwargs) -> None:
        self.infos.append(args)

    def warning(self, *args, **_kwargs) -> None:
        pass

    def error(self, *args, **_kwargs) -> None:
        pass

    def debug(self, *args, **_kwargs) -> None:
        pass

    def exception(self, *args, **_kwargs) -> None:
        pass

    def opt(self, **_kwargs):
        return self


def test_nonstream_success_is_logged_exactly_once():
    cap = _CapLogger()
    with patch.object(client_mod, "ChatOpenAI", return_value=_FakeLLM()), \
            patch.object(client_mod, "logger", cap):
        svc = LLMService(base_url="http://x/v1", model="m", api_key="k")
        got = asyncio.run(svc.invoke_json("sys", "user"))

    assert got == {"ok": 1}
    success = [a for a in cap.infos if a and "LLM 调用成功" in str(a[0])]
    assert len(success) == 1


def test_call_policy_should_retry_is_the_single_judgement():
    policy = CallPolicy(LLMCallConfig(max_retries=2))
    assert policy.should_retry(1, httpx.ConnectError("x"))
    assert not policy.should_retry(3, httpx.ConnectError("x"))
    assert not policy.should_retry(1, ValueError("code bug"))
    # 流式已推送内容后禁止重放
    assert not policy.should_retry(1, httpx.ConnectError("x"), emitted=True)


# ---------- 请求级预算覆盖所有取数客户端 ----------

def test_timeout_policy_caps_all_upstream_reads_to_remaining_budget():
    request_deadline.clear_deadline()
    assert TimeoutPolicies.RAG.timeout(total=12.0).read == 12.0  # 未绑定预算时原样

    request_deadline.bind_deadline(0.05)
    try:
        for policy in (
            TimeoutPolicies.RAG, TimeoutPolicies.RAG_BY_IDS, TimeoutPolicies.INFO_QUERY,
            TimeoutPolicies.DOC2MD, TimeoutPolicies.KEYWORDS, TimeoutPolicies.AUX,
        ):
            assert policy.timeout(total=12.0).read <= 0.05
            assert policy.timeout().read <= 0.05
            assert policy.timeout().connect <= 5.0
    finally:
        request_deadline.clear_deadline()


# ---------- 参数解析的脏输出防御 ----------

def test_compute_cycle_survives_invalid_starttime():
    cycle = QueryParameterBuilder.compute_cycle({"starttime": "不是时间"})
    assert len(cycle) == 8 and cycle.endswith("01")


def test_time_parser_survives_non_object_llm_output():
    class _LLM:
        async def invoke_json(self, **_kwargs):
            return ["脏输出"]

    got = asyncio.run(QueryParameterBuilder().parse_time_range(
        _LLM(), "今年5月余额", {"time": ["5月"]}, "2026-01-10 10:00:00"
    ))
    assert isinstance(got, dict) and {"starttime", "endtime", "time_jf", "time_tj"} <= set(got)


# ---------- 两条匹配链路共用一份分支标志 ----------

def test_match_flags_are_shared_by_both_match_paths():
    qa = {
        "index": 1, "access_key": "k1", "question": "q", "answer": "a",
        "metadata": {"跳转": "流量", "多接口": "是", "查询sql/接口": "接口-X"},
    }
    flags = extract_match_flags(qa, 1)
    assert set(flags) == set(empty_match_flags())
    assert flags["needs_redirection"] and flags["redirection_uri"] == "流量"
    assert flags["needs_info_query"] and flags["is_multi_api"]

    got = asyncio.run(StuffMatchedQAService().stuff_matched_qa(
        retrieved_qa=[qa],
        candidate_qa=[{"candidate_index": 1}],
        last_matched_qa=[],
        history_id="talk-0",
    ))
    assert set(got) == set(flags)
    assert got["matched_qa"] == flags["matched_qa"]


# ---------- messages 事件形状与空匹配保护 ----------

def test_redirection_messages_carries_request_id_and_tolerates_empty_match():
    emitted: list[dict] = []
    bind_request_id("rid-r")
    try:
        with patch.object(rd_mod, "get_stream_writer", return_value=emitted.append):
            key = asyncio.run(rd_mod.RedirectionService().redirection(
                "uri", [{"access_key": "k"}], "s", "123"))
            empty = asyncio.run(rd_mod.RedirectionService().redirection("uri", [], "s", None))
    finally:
        clear_request_id()

    assert key == "k" and empty == ""
    messages = [e for e in emitted if e.get("type") == "messages"]
    assert messages and all(m["request_id"] == "rid-r" for m in messages)


# ---------- 治理票据回收：显式 opt-in，默认无副作用 ----------

def test_ready_settle_stale_is_opt_in():
    class _Probe:
        async def probe(self):
            return True

    class _Redis:
        async def ping(self):
            return True

    class _Stats:
        def stats(self):
            return {}

    class _Governor(_Stats):
        def stale_keys(self):
            return []

    class _Ctx:
        gbase = _Probe()
        redis = _Redis()
        startup_degraded: dict = {}
        llm_limiter = _Stats()
        governance = _Stats()
        llm_cache = _Stats()
        governors = {"ANS_LLM": _Governor()}

        def __init__(self) -> None:
            self.settled = 0

        async def settle_stale_governors(self):
            self.settled += 1
            return 3

    ctx = _Ctx()
    app = FastAPI()
    app.include_router(routes.router)
    app.state.context = ctx
    client = TestClient(app)

    plain = client.get("/ready")
    assert plain.status_code == 200
    assert "stale_settled" not in plain.json()
    assert ctx.settled == 0

    opt_in = client.get("/ready?settle_stale=1")
    assert opt_in.status_code == 200
    assert opt_in.json()["stale_settled"] == 3
    assert ctx.settled == 1
