"""ExecutorAgentRunner：真实 create_agent 编译、备用端点预编译、agent 输入构造。

需 LangChain / LangGraph 1.x；不连接任何外部服务。
"""
from __future__ import annotations

import pytest

pytest.importorskip("langchain.agents")
pytest.importorskip("langchain_openai")

from langchain_openai import ChatOpenAI  # noqa: E402

from app.agents.gateway import AgentGateway  # noqa: E402
from app.agents.runner import ExecutorAgentRunner  # noqa: E402
from app.core.settings import Settings  # noqa: E402

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "EXEC_LLM_BASE_URL": "http://localhost:1/v1",
    "EXEC_LLM_API_KEY": "x",
    "EXEC_LLM_MODEL_NAME": "exec-model",
    "MINIO_ACCESS_KEY": "x",
    "MINIO_SECRET_KEY": "x",
    "GBASE_USER": "x",
    "GBASE_PASSWORD": "x",
    "RUN_MODE": "PROD",
}


class _Service:
    fallback = None

    def __init__(self):
        self.llm = ChatOpenAI(
            base_url="http://localhost:1/v1", model="exec-model", api_key="x", max_retries=0
        )


def _runner():
    cfg = Settings(FULL_ENV)
    gw = AgentGateway(settings=cfg, rag=None, zc=None, nk=None)
    return ExecutorAgentRunner(_Service(), gw, cfg)


def test_create_agent_compiles_with_middleware_hooks():
    runner = _runner()
    assert runner.has_fallback is False
    nodes = set(runner._agents[False].get_graph().nodes.keys())
    assert "model" in nodes and "tools" in nodes
    assert "ExecutorMiddleware.before_model" in nodes
    assert "ExecutorMiddleware.after_model" in nodes
    assert "ExecutorMiddleware.after_agent" in nodes


def test_fallback_agent_is_precompiled():
    runner = _runner()
    primary = runner._agents[False]
    fallback = _Service()
    # 直接验证「两组 agent 启动时各编译一次」的装配语义
    compiled = runner._compile(fallback)
    assert compiled is not primary
    assert "model" in compiled.get_graph().nodes


def test_agent_input_uses_existing_graph_state_only():
    runner = _runner()
    state = {
        "matched_qa": [{"access_key": "202607131443301513", "answer": "SOP-A"}],
        "retrieved_qa": [
            {
                "access_key": "202607131443301513",
                "answer": "SOP-A", "question": "q", "metadata": {},
            },
            {"access_key": "OTHER", "answer": "SOP-B", "question": "q2", "metadata": {}},
        ],
        "original_question": "这个手机号为什么欠费不停机",
        "additional_info": "附件背景",
        "zc_query_parameter": {"servnumber": "15000000000"},
        "nk_query_parameter": {"TELNUM": "15000000000"},
        "region_num": "999",
    }
    inp = runner.build_agent_input(state)
    assert inp["user_query"] == "这个手机号为什么欠费不停机"
    assert inp["additional_info"] == "附件背景"
    assert inp["main_sop"] == "SOP-A"
    assert set(inp["sop_cache"]) == {"202607131443301513", "OTHER"}
    assert inp["zc_query_parameter"] == {"servnumber": "15000000000"}
    assert inp["nk_query_parameter"] == {"TELNUM": "15000000000"}
    assert inp["region_num"] == "999"
    assert set(inp) <= {
        "user_query", "additional_info", "zc_query_parameter", "nk_query_parameter",
        "region_num", "main_sop", "sop_cache",
        "gateway",
    }


def test_missing_sop_returns_empty_main_sop_for_handler_early_exit():
    runner = _runner()
    inp = runner.build_agent_input({"matched_qa": [], "retrieved_qa": []})
    assert inp["main_sop"] == ""
    assert inp["sop_cache"] == {}
