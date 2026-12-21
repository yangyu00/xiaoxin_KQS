"""L2 修复的回归网：契约形状冻结 + 两条链路对齐开关的语义验证。

L2 允许「行为对齐」但不允许「形状变化」，因此本文件分两组：

1. golden：提示词字节快照、emit 白名单、边表、适配器常量、状态/配置键集合、
   /ready 三类 stats 键集合、make_node 的 SSE 事件形状——任一改动即失败；
2. 开关语义：CallPolicy 的两个 Agent 开关默认关闭，开启后
   AgentDispatcher / agent_model() 的行为符合「不重复输出、不与 invoke_* 叠加」。
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest

from app.agents.dispatcher import AgentDispatcher
from app.agents.event_adapter import CURRENT_NODE, REDIRECTION_KEYWORDS
from app.agents.governance import GovernanceCallbackHandler
from app.agents.prompts import build_system_prompt, build_user_prompt
from app.api import routes
from app.core.stream_events import processing_event
from app.domain.state import GraphState, initial_state
from app.infrastructure.llm import (
    CallPolicy,
    CircuitBreaker,
    CircuitState,
    LLMCallConfig,
    LLMRateLimiter,
    ResponseCache,
)
from app.infrastructure.llm.client import LLMService
from app.services.answer_generation import AnswerGenerationService
from app.workflow import nodes, routing
from app.workflow.tracking import NodeSpec, make_node

ROOT = Path(__file__).resolve().parents[1]

# 提示词文本逐字节不变。
PROMPT_GOLDEN = {
    "ans_system|False|False": "eb9636033a5f77a4",
    "ans_system|False|True": "9182b4aff2002c59",
    "ans_system|True|False": "53d106b9a6803bcd",
    "ans_system|True|True": "142991b726b4a0ee",
    "system|DEV|''": "56fc81c6c00eba1c",
    r"system|DEV|'SOP-原文\n第二行'": "1f7f1825585a6872",
    "system|PROD|''": "56fc81c6c00eba1c",
    r"system|PROD|'SOP-原文\n第二行'": "1f7f1825585a6872",
    "system|TEST|''": "2a1f890d4dd082c6",
    r"system|TEST|'SOP-原文\n第二行'": "091e82d63647991b",
    "user|''": "cf74f458b7ee29f9",
    "user|'附件报错正文'": "c6c9877aac88eaf2",
    "user|None": "cf74f458b7ee29f9",
}

EXPECTED_EMIT = {
    "skip_connection": ["final_answer", "last_matched_qa", "error"],
    "stuff_matched_qa": ["matched_qa", "needs_info_query", "needs_redirection",
                         "redirection_uri", "final_answer", "error"],
    "is_spec_answer": ["final_answer", "error"],
    "attachment_data_extract": ["final_answer", "additional_info", "error"],
    "preprocess_query": ["original_question", "cleaned_question", "minimal_question",
                         "extracted_info", "cached_phone", "error"],
    "rag_query": ["retrieved_qa", "final_answer", "error"],
    "candidate_select": ["candidate_qa", "final_answer", "error"],
    "get_similar_qa": ["error"],
    "qa_match": ["matched_qa", "needs_info_query", "needs_redirection",
                 "redirection_uri", "final_answer", "error"],
    "info_query": ["matched_qa", "zc_query_parameter", "nk_query_parameter",
                   "cached_phone", "after_info_query", "error"],
    "redirection": ["access_key", "cached_phone", "error"],
    "answer_generation": ["access_key", "final_answer", "attachment_exists", "error"],
    "attachment_judge": ["show_attachment", "error"],
    "multi_api": ["final_answer", "needs_redirection", "redirection_uri", "error"],
}

EXPECTED_STATE_KEYS = [
    "access_key", "additional_info", "after_info_query", "attachment_exists",
    "cached_phone", "candidate_qa", "cleaned_question", "create_time",
    "current_node", "error", "extracted_info", "file_id_list", "final_answer",
    "history_id", "include_999", "is_multi_api", "just_get_similar_qa",
    "last_matched_qa", "matched_qa", "minimal_question", "needs_info_query",
    "needs_redirection", "nk_query_parameter", "node_durations",
    "original_question", "redirection_uri", "region_num", "retrieved_qa",
    "session_id", "show_attachment", "total_duration",
    "user_id", "zc_query_parameter",
]

EXPECTED_SSE = [
    {"type": "messages",
     "keys": ["current_node", "node_state", "output", "request_id", "type"]},
    {"type": "logs",
     "keys": ["current_node", "error", "final_answer", "node_duration",
              "request_id", "total_duration", "type"]},
]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _prompt_snapshot() -> dict:
    out = {}
    for mode in ("TEST", "PROD", "DEV"):
        for sop in ("", "SOP-原文\n第二行"):
            out[f"system|{mode}|{sop!r}"] = _sha(build_system_prompt(sop, mode))
    for info in (None, "", "附件报错正文"):
        out[f"user|{info!r}"] = _sha(build_user_prompt(
            current_date="2026-12-21",
            user_query="怎么查账单",
            additional_info=info,
            zc_query_parameter={"servnumber": "13800000000", "api_code": "X"},
        ))
    svc = AnswerGenerationService(None)
    for has_info in (False, True):
        for att in (False, True):
            out[f"ans_system|{has_info}|{att}"] = _sha(
                svc._get_system_prompt(has_additional_info=has_info, attachment_exists=att)
            )
    return out


# ---------- golden：形状冻结 ----------

def test_prompt_bytes_are_frozen():
    assert _prompt_snapshot() == PROMPT_GOLDEN


def test_node_emit_whitelist_is_frozen():
    assert {s.name: list(s.emit) for s in nodes.NODE_SPECS} == EXPECTED_EMIT


def test_route_tables_and_adapter_are_frozen():
    assert routing.ENTRY_NODE == "skip_connection"
    assert [r.source for r in routing.CONDITIONAL_ROUTES] == [
        "skip_connection", "stuff_matched_qa", "is_spec_answer",
        "attachment_data_extract", "rag_query", "candidate_select",
        "qa_match", "info_query", "multi_api",
    ]
    assert [list(e) for e in routing.STATIC_EDGES] == [
        ["preprocess_query", "rag_query"],
        ["answer_generation", "attachment_judge"],
        ["get_similar_qa", "__end__"],
        ["redirection", "__end__"],
        ["attachment_judge", "__end__"],
    ]
    assert routes.HEARTBEAT_INTERVAL_SECONDS == 15.0
    assert routes.SERVICE_NAME == "knowledge-qa-system"
    assert CURRENT_NODE == "multi_api"
    assert list(REDIRECTION_KEYWORDS) == ["账单", "流量", "家庭宽带", "余额溯源"]


def test_state_and_env_key_sets_are_frozen():
    assert sorted(GraphState.__annotations__) == EXPECTED_STATE_KEYS
    assert sorted(initial_state(question="q")) == EXPECTED_STATE_KEYS
    keys = {
        line.split("=", 1)[0]
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    assert len(keys) == 72
    assert "SELF_HOST" in keys


def test_ready_stats_shapes_are_frozen():
    limiter = LLMRateLimiter(60, 1000)
    cache = ResponseCache()
    gov = GovernanceCallbackHandler(
        limiter=limiter, breaker=CircuitBreaker(), cache=cache
    )
    assert sorted(limiter.stats()) == [
        "requests_available", "rpm", "tokens_available", "tpm", "wait_count",
    ]
    assert sorted(cache.stats()) == ["dedup_hits", "entries", "hits", "inflight"]
    assert sorted(gov.stats()) == ["precharged", "prompts", "started"]


def test_make_node_sse_shapes_are_frozen():
    captured: list[dict] = []

    async def handler(state, ctx):
        return {
            "final_answer": "答案", "error": "",
            "internal_probe": object(),  # 不在 emit 白名单，必须被过滤
            "node_durations": {},
        }

    spec = NodeSpec(
        name="answer_generation", handler=handler,
        description="正在运行<答案生成>节点",
        emit=("access_key", "final_answer", "attachment_exists", "error"),
        error_prefix="答案生成失败",
        on_error={"final_answer": "fallback"},
    )
    with patch("app.workflow.tracking.get_stream_writer", return_value=captured.append):
        asyncio.run(make_node(spec, object())(initial_state(question="q")))
    assert [
        {"type": e["type"], "keys": sorted(e.keys())} for e in captured
    ] == EXPECTED_SSE


def test_processing_event_shape_and_field_order():
    # routes.py 用 json.dumps 按插入顺序输出，字段顺序同样属于契约。
    assert list(processing_event("logs", "candidate_select", "r", rid="rid-1")) == [
        "type", "current_node", "node_state", "output", "request_id",
    ]
    assert processing_event("messages", "redirection", "x") == {
        "type": "messages", "current_node": "redirection",
        "node_state": "processing", "output": "x",
    }


# ---------- 开关：默认行为不变，开启后对齐 ----------

def _service(config: LLMCallConfig) -> LLMService:
    return LLMService(
        base_url="http://localhost:1/v1", model="m", api_key="x", config=config,
    )


def test_alignment_switches_are_declared_in_env_templates():
    """两个 Agent 开关键名必须可从配置模板发现，默认值仍为全关。"""
    from app.core.settings import Settings

    cfg = Settings({
        "AGENT_LLM_MAX_RETRIES": "2",
        "AGENT_FALLBACK_ON_FIRST_ERROR": "true",
    })
    assert cfg.LLM_CALL.agent_max_retries == 2
    assert cfg.LLM_CALL.agent_fallback_on_first_error is True
    assert Settings({}).LLM_CALL.agent_max_retries == 0
    assert Settings({}).LLM_CALL.agent_fallback_on_first_error is False
    for name in (".env", ".env.example"):
        lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
        keys = {
            line.split("=", 1)[0].strip() for line in lines
            if line.strip() and not line.lstrip().startswith("#") and "=" in line
        }
        assert "AGENT_LLM_MAX_RETRIES" in keys
        assert "AGENT_FALLBACK_ON_FIRST_ERROR" in keys


def test_context_shares_one_policy_object_between_links():
    from app.bootstrap import AppContext
    from app.core.settings import Settings

    env = {
        "INT_LLM_BASE_URL": "http://localhost:1/v1",
        "INT_LLM_API_KEY": "x", "INT_LLM_MODEL_NAME": "m",
        "ANS_LLM_BASE_URL": "http://localhost:1/v1",
        "ANS_LLM_API_KEY": "x", "ANS_LLM_MODEL_NAME": "m",
        "MINIO_ACCESS_KEY": "x", "MINIO_SECRET_KEY": "x",
        "GBASE_USER": "x", "GBASE_PASSWORD": "x", "RUN_MODE": "PROD",
    }
    ctx = AppContext(Settings(env))
    # ANS 与 EXEC 是同一模型端点的两条调用链路：端点身份、调用策略、
    # 熔断器、配额与缓存全部共享，处理逻辑仍各自独立。
    assert ctx.settings.EXEC_LLM is ctx.settings.ANS_LLM
    assert ctx.exec_llm._model == ctx.answer_llm._model
    assert ctx.exec_llm._cfg is ctx.answer_llm._cfg
    assert ctx.exec_llm.breaker is ctx.answer_llm.breaker
    assert ctx.exec_llm.limiter is ctx.answer_llm.limiter
    assert ctx.exec_llm.cache is ctx.answer_llm.cache
    assert ctx.governance.breaker is ctx.answer_llm.breaker
    assert ctx.agent_dispatcher._policy.cfg is ctx.exec_llm._cfg
    assert ctx.exec_llm._policy.cfg is ctx.exec_llm._cfg
    assert (
        ctx.exec_llm._policy.sdk_max_retries
        == ctx.agent_dispatcher._policy.sdk_max_retries == 0
    )


def test_call_policy_defaults_keep_old_behavior():
    cfg = LLMCallConfig()
    policy = CallPolicy(cfg)
    assert policy.sdk_max_retries == 0
    assert policy.allow_agent_fallback_on_first_error is False
    svc = _service(cfg)
    assert svc.agent_model() is svc.llm
    assert svc.llm.max_retries == 0


def test_call_policy_aligns_agent_retries_when_enabled():
    cfg = LLMCallConfig(agent_max_retries=2, timeout=17.0)
    svc = _service(cfg)
    model = svc.agent_model()
    assert model is not svc.llm
    assert model.max_retries == 2
    assert svc.llm.max_retries == 0  # invoke_* 链路不与 SDK 重试叠加
    assert model.model_name == svc.llm.model_name
    assert model.model_kwargs == svc.llm.model_kwargs  # 同一份构造口径


def test_call_policy_run_retries_then_succeeds():
    cfg = LLMCallConfig(max_retries=2, retry_jitter=0.0, retry_backoff_base=0.0)
    policy = CallPolicy(cfg)
    calls: list[int] = []
    failures: list[dict] = []
    retries: list[dict] = []

    async def coro():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("boom")
        return "ok"

    result, attempt = asyncio.run(policy.run(
        lambda: coro(), call_type="t", system_prompt="s", user_input="u",
        on_failure=lambda **kw: failures.append(kw),
        on_retry=lambda **kw: retries.append(kw),
    ))
    assert (result, attempt) == ("ok", 3)
    assert len(calls) == 3 and len(retries) == 2 and failures == []


def test_call_policy_run_does_not_retry_unclassified():
    cfg = LLMCallConfig(max_retries=3, retry_jitter=0.0, retry_backoff_base=0.0)
    policy = CallPolicy(cfg)
    failures: list[dict] = []

    async def coro():
        raise ValueError("bug")

    with pytest.raises(ValueError):
        asyncio.run(policy.run(
            lambda: coro(), call_type="t", system_prompt="s", user_input="u",
            on_failure=lambda **kw: failures.append(kw),
            on_retry=lambda **kw: None,
        ))
    assert len(failures) == 1


class _ExecLLM:
    _model = "exec-model"
    fallback = None

    def __init__(self, breaker):
        self.breaker = breaker


class _Runner:
    has_fallback = True

    def __init__(self, *, fail_first=False, fail_after_chunk=False, chunks=()):
        self.seen: list[bool] = []
        self.fail_first = fail_first
        self.fail_after_chunk = fail_after_chunk
        self.chunks = chunks

    async def astream(self, agent_input, *, use_fallback=False):
        self.seen.append(use_fallback)
        if not use_fallback and self.fail_first:
            raise ConnectionError("boom")
        for chunk in self.chunks:
            yield chunk
        if not use_fallback and self.fail_after_chunk:
            raise ConnectionError("boom")


def _collect(dispatcher, agent_input=None):
    async def go():
        return [(m, c) async for m, c in dispatcher.astream(agent_input or {})]
    return asyncio.run(go())


def test_dispatcher_choose_is_read_only_and_equivalent_to_old_expression():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)
    runner = _Runner()
    dispatcher = AgentDispatcher(exec_llm=_ExecLLM(breaker), runner=runner)
    assert dispatcher.choose() is False
    breaker.record_failure()
    assert breaker.state == CircuitState.OPEN
    assert dispatcher.choose() is True
    assert breaker._half_open_inflight == 0  # 只读预判不占半开名额
    assert dispatcher.choose() == (not breaker.allows_probe() and runner.has_fallback)


def test_dispatcher_switch_off_keeps_first_error_behavior():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)
    runner = _Runner(fail_first=True)
    dispatcher = AgentDispatcher(
        exec_llm=_ExecLLM(breaker), runner=runner, policy=CallPolicy(LLMCallConfig())
    )
    with pytest.raises(ConnectionError):
        _collect(dispatcher)
    assert runner.seen == [False]


def test_dispatcher_switch_on_falls_back_only_before_first_event():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)
    runner = _Runner(fail_first=True, chunks=(("custom", {"type": "logs"}),))
    cfg = LLMCallConfig(agent_fallback_on_first_error=True)
    dispatcher = AgentDispatcher(
        exec_llm=_ExecLLM(breaker), runner=runner, policy=CallPolicy(cfg)
    )
    assert _collect(dispatcher) == [("custom", {"type": "logs"})]
    assert runner.seen == [False, True]  # 只补切一次，事件不重复


def test_dispatcher_never_switches_after_output_started():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)
    runner = _Runner(fail_after_chunk=True, chunks=(("messages", ("tok", {})),))
    cfg = LLMCallConfig(agent_fallback_on_first_error=True)
    dispatcher = AgentDispatcher(
        exec_llm=_ExecLLM(breaker), runner=runner, policy=CallPolicy(cfg)
    )
    with pytest.raises(ConnectionError):
        _collect(dispatcher)
    assert runner.seen == [False]  # 避免备用链路重复推送 answer_chunk
