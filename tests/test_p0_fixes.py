"""P0 修复回归：熔断半开自愈、共用规则/转换实现、固定地址口径。"""
from __future__ import annotations

import asyncio
import copy
import importlib
from unittest.mock import patch

import app.services.answer_generation as answer_generation
import app.services.rule_match as rule_match
import app.workflow.handlers as handlers
from app.bootstrap import AppContext
from app.core.settings import Settings
from app.data_acquisition.party_interfaces.nengkai import display
from app.domain import rule_conditions
from app.infrastructure.llm.circuit_breaker import CircuitBreaker, CircuitState
from app.infrastructure.llm.errors import CircuitOpenError
from app.infrastructure.llm.governance import CallGovernor, LogContext, estimate_tokens
from app.infrastructure.llm.ratelimit import LLMRateLimiter

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "ANS_LLM_FALLBACK_BASE_URL": "http://localhost:2/v1",
    "ANS_LLM_FALLBACK_API_KEY": "x",
    "ANS_LLM_FALLBACK_MODEL_NAME": "ans-fallback",
    "MINIO_HOST": "134.84.27.98",
    "MINIO_ACCESS_KEY": "x",
    "MINIO_SECRET_KEY": "x",
    "GBASE_USER": "x",
    "GBASE_PASSWORD": "x",
    "RUN_MODE": "PROD",
}


# ---------- P0-1：熔断检查点收敛 ----------

def test_allows_probe_is_read_only_and_never_locks_half_open():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0, half_open_max=1)
    breaker.record_failure()
    assert breaker.state == CircuitState.OPEN
    # 节点层的只读预判不得改状态、不得占用名额
    assert breaker.allows_probe() is False
    assert breaker.state == CircuitState.OPEN
    assert breaker._half_open_inflight == 0


def test_breaker_recovers_after_single_probe():
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=0.0, half_open_max=1)
    breaker.record_failure()
    assert breaker.allows_probe() is True
    breaker.check()  # 唯一的名额占用点
    assert breaker.state == CircuitState.HALF_OPEN
    breaker.record_success()  # 由回调的 on_llm_end 配对释放
    assert breaker.state == CircuitState.CLOSED
    assert breaker._half_open_inflight == 0


def test_governor_begin_cleans_up_when_breaker_open():
    """熔断打开时 begin 快速失败，不登记票据、不占用名额。"""
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)
    breaker.record_failure()
    governor = CallGovernor(
        limiter=LLMRateLimiter(), breaker=breaker, cache=object(), label="ANS_LLM"
    )
    try:
        asyncio.run(governor.begin(
            estimate_tokens(["x"]), LogContext(call_type="ANS_LLM"), key="open"
        ))
    except CircuitOpenError:
        pass
    else:
        raise AssertionError("熔断打开时 begin 应抛 CircuitOpenError")
    assert governor.stats() == {"precharged": 0, "started": 0, "prompts": 0}


def test_governor_begin_releases_slot_when_limiter_times_out():
    """begin 的 try 块成对回收：配额等待超时也要退还已占用的半开名额。"""
    import pytest

    breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=0.0, half_open_max=1)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state == CircuitState.OPEN
    governor = CallGovernor(
        limiter=LLMRateLimiter(rpm=0, tpm=10, max_wait=0.0),
        breaker=breaker, cache=object(), label="ANS_LLM",
    )
    with pytest.raises(TimeoutError):
        asyncio.run(governor.begin(
            estimate_tokens(["x" * 400]), LogContext(call_type="ANS_LLM"), key="timeout"
        ))
    assert breaker._half_open_inflight == 0
    assert governor.stats() == {"precharged": 0, "started": 0, "prompts": 0}


def test_multi_api_no_longer_selects_fallback_graph_or_consumes_slot():
    """熔断切换已下沉到 awrap_model_call，节点层只读预判整套退场。"""
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0, half_open_max=1)
    breaker.record_failure()
    seen = []

    class _Fallback:
        _model = "ans-fallback"

    class _ExecLLM:
        _model = "exec-model"
        fallback = _Fallback()

    _ExecLLM.breaker = breaker

    class _Runner:
        has_fallback = True

        def build_agent_input(self, state):
            return {"main_sop": "SOP"}

        async def astream(self, agent_input, *, use_fallback=False):
            seen.append(use_fallback)
            for chunk in ():
                yield chunk

    class _Ctx:
        exec_llm = _ExecLLM()
        exec_agent = _Runner()

    with patch.object(handlers, "get_stream_writer", return_value=lambda e: None):
        asyncio.run(handlers.multi_api({}, _Ctx()))

    assert seen == [False]  # 单一编译图照常执行
    assert breaker._half_open_inflight == 0  # 节点层不占用半开名额
    assert breaker.state == CircuitState.OPEN


def test_exec_fallback_agent_has_independent_breaker():
    ctx = AppContext(Settings(FULL_ENV))
    assert ctx.exec_llm.fallback is not None
    assert ctx.exec_agent.has_fallback
    assert ctx.exec_llm.fallback.breaker is not ctx.exec_llm.breaker
    assert ctx.governance.breaker is ctx.exec_llm.breaker
    # 合并后 answer_llm 与 exec_llm 指向同一模型端点、共享熔断与调用策略，
    # 但仍是两个 LLMService 实例（invoke_stream 与 create_agent 各自独立）。
    assert ctx.exec_llm is not ctx.answer_llm
    assert ctx.exec_llm._model == ctx.answer_llm._model
    assert ctx.exec_llm._cfg is ctx.answer_llm._cfg
    assert ctx.exec_llm.breaker is ctx.answer_llm.breaker
    assert ctx.answer_llm.fallback is not None
    # 备用端点由治理中间件的独立 governor 记账，不再靠挂在 ChatOpenAI 上的回调
    middleware = ctx.exec_agent.governance_middleware
    assert middleware.governor is ctx.governance
    assert middleware.has_fallback
    assert middleware.fallback_governor.breaker is ctx.exec_llm.fallback.breaker
    assert middleware.fallback_governor.label == "ANS_LLM_FALLBACK"
    assert middleware.fallback_governor.breaker is not ctx.governance.breaker


# ---------- P0-2：两套实现合并 ----------

def test_rule_conditions_are_shared_and_robust():
    # 包名被 tools/__init__.py 导出的同名工具遮蔽，按模块路径取真实模块
    gk = importlib.import_module("app.agents.tools.get_knowledge")
    assert rule_match.check_match is gk.check_match is rule_conditions.check_match
    assert rule_match.parse_condition is gk.parse_condition
    assert rule_conditions.check_match("x", [{"type": "and", "keywords": []}]) is False

    # 非法正则在普通链路不再把整个 candidate_select 节点带崩
    service = rule_match.RuleMatchService()
    qa = [{
        "index": 0, "access_key": "a", "question": "q",
        "metadata": {"停止匹配": "/*[*/"},
    }]
    filtered, reasons = asyncio.run(service.rule_match_with_reasons(qa, "任意问题"))
    assert [item["index"] for item in filtered] == [0]
    assert reasons == []


def test_nengkai_display_is_shared_and_converted_units_are_translated():
    assert answer_generation.convert_units is display.convert_units
    assert answer_generation.rename_keys is display.rename_keys

    raw = [{
        "privList": [
            {"attrType": "2", "freeVolumn": "3600",
             "shareinfoList": [{"usedRes": "120"}]},
            {"attrType": "5", "freeVolumn": "2048"},
        ]
    }]
    # 普通分支（answer_generation）
    plain = answer_generation.rename_keys(answer_generation.convert_units(copy.deepcopy(raw)))
    # agent 分支（get_nengkai_info -> to_display）
    agent = display.to_display(
        display.extract_busiinfos({"result": {"BUSIINFOS": copy.deepcopy(raw)}})
    )
    assert agent == {"项目0": plain[0]}
    units = [priv["量的单位"] for priv in agent["项目0"]["资费列表"]]
    assert units == ["时长(分钟)", "流量(GB)"]


# ---------- P0-3：MINIO_HOST 写死的固定地址 ----------

def test_minio_host_is_literal_and_not_rendered_from_self_host():
    cfg = Settings({**FULL_ENV, "SELF_HOST": "10.0.0.1"})
    assert cfg.MINIO.host == "134.84.27.98"  # 不随 SELF_HOST 变化
    assert cfg.validate() == []

    bad = Settings({**FULL_ENV, "MINIO_HOST": "${SELF_HOST}"})
    assert bad.MINIO.host == "${SELF_HOST}"  # 自定义 env 未经 dotenv，占位符不展开
    assert any("MINIO_HOST" in p and "SELF_HOST" in p for p in bad.validate())
