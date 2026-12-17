"""工作流静态结构与分支决策测试：不连接任何外部服务。"""
from __future__ import annotations

import asyncio
import inspect

from langgraph.graph import END

from app.core.context import AppContext
from app.core.settings import Settings
from app.domain.state import GraphState, initial_state
from app.workflow import routing
from app.workflow.graph import create_workflow
from app.workflow.nodes import NODE_SPECS, build_nodes
from app.workflow.tracking import _next_duration_key, make_node

NODE_NAMES = {spec.name for spec in NODE_SPECS}

TEST_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "EXEC_LLM_BASE_URL": "http://localhost:1/v1",
    "EXEC_LLM_API_KEY": "exec-key",
    "EXEC_LLM_MODEL_NAME": "exec-model",
    "RUN_MODE": "PROD",
    "MINIO_ACCESS_KEY": "x",
    "MINIO_SECRET_KEY": "x",
    "GBASE_USER": "x",
    "GBASE_PASSWORD": "x",
}


def test_node_specs_are_unique_and_reference_valid_state_keys():
    assert len(NODE_SPECS) == 14
    assert len(NODE_NAMES) == len(NODE_SPECS)
    declared = set(GraphState.__annotations__)
    for spec in NODE_SPECS:
        assert callable(spec.handler), spec.name
        assert set(spec.emit) <= declared, spec.name
        assert set(spec.on_error) <= declared, spec.name


def test_every_route_target_is_a_registered_node():
    valid_targets = NODE_NAMES | {END}
    assert routing.ENTRY_NODE in NODE_NAMES

    for rule in routing.CONDITIONAL_ROUTES:
        assert rule.source in NODE_NAMES, rule.source
        assert set(rule.targets) <= valid_targets, rule.source
    for source, target in routing.STATIC_EDGES:
        assert source in NODE_NAMES, source
        assert target in valid_targets, target


def test_after_skip_connection():
    base = initial_state(question="q")
    assert routing.after_skip_connection(base) == "is_spec_answer"
    assert routing.after_skip_connection({**base, "final_answer": "done"}) == "answer_generation"
    assert routing.after_skip_connection({**base, "history_id": "h"}) == "stuff_matched_qa"


def test_after_matched_covers_all_branches():
    base = initial_state(question="q")
    matched = {**base, "matched_qa": [{"matched_index": 1}]}

    assert routing.after_matched(base) == "answer_generation"
    assert routing.after_matched({**base, "needs_redirection": True}) == "redirection"
    assert routing.after_matched({**matched, "needs_info_query": True}) == "info_query"
    assert routing.after_matched({**matched, "is_multi_api": True}) == "info_query"
    assert routing.after_matched({**matched, "is_multi_api": True, "after_info_query": True}) == "multi_api"


def test_after_candidate_select_shortcut():
    base = initial_state(question="q")
    assert routing.after_candidate_select({**base, "just_get_similar_qa": True}) == "get_similar_qa"
    assert routing.after_candidate_select(base) == "answer_generation"
    assert routing.after_candidate_select({**base, "candidate_qa": [{}]}) == "qa_match"
    assert routing.after_candidate_select({**base, "final_answer": "x"}) == "answer_generation"


def test_duplicate_node_duration_keys_have_no_hard_limit():
    durations = {f"x#{i}": 0.1 for i in range(2, 31)}
    durations["x"] = 0.1
    assert _next_duration_key("x", durations) == "x#31"
    assert _next_duration_key("y", durations) == "y"


def test_events_always_go_to_custom_stream():
    """节点事件恒定走 custom stream：不存在 debug / 运行模式开关。"""
    assert "debug" not in inspect.signature(make_node).parameters
    assert list(inspect.signature(build_nodes).parameters) == ["ctx"]
    assert list(inspect.signature(create_workflow).parameters) == ["ctx"]


def test_workflow_compiles_with_injected_dependencies():
    cfg = Settings(TEST_ENV)
    ctx = AppContext(cfg)
    try:
        assert set(build_nodes(ctx)) == NODE_NAMES
        graph = create_workflow(ctx)
        assert NODE_NAMES <= set(graph.get_graph().nodes.keys())
    finally:
        asyncio.run(ctx.http.aclose())
