"""工作流装配：只负责把节点表和边表交给 LangGraph。

工作流在 lifespan 注入依赖后由 ``create_workflow`` 构建，便于测试替换依赖。"""
from __future__ import annotations

from langgraph.graph import StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.core.context import AppContext
from app.core.settings import Settings
from app.domain.state import GraphState
from app.workflow.nodes import build_nodes
from app.workflow.routing import CONDITIONAL_ROUTES, ENTRY_NODE, STATIC_EDGES


def create_workflow(ctx: AppContext, settings: Settings) -> CompiledStateGraph:
    graph = StateGraph(GraphState)

    for name, node in build_nodes(ctx, settings).items():
        graph.add_node(name, node)

    graph.set_entry_point(ENTRY_NODE)

    for rule in CONDITIONAL_ROUTES:
        graph.add_conditional_edges(
            rule.source,
            rule.route,
            {target: target for target in rule.targets},
        )

    for source, target in STATIC_EDGES:
        graph.add_edge(source, target)

    return graph.compile()
