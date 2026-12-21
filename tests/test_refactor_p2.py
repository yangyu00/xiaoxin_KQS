"""P2 整改回归：长跑约束、就绪自愈与时钟收口，不连接任何外部服务。"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import routes
from app.core import defaults
from app.domain.state import initial_state


class _SlowWorkflow:
    def __init__(self, delay=0.0, closed=None):
        self.delay = delay
        self.closed = closed

    def astream(self, state, *, stream_mode, config=None):
        async def _gen():
            try:
                if self.delay:
                    await asyncio.sleep(self.delay)
                yield {"type": "logs", "output": "e0"}
            finally:
                if self.closed is not None:
                    self.closed.append(True)

        return _gen()


def _app(workflow):
    app = FastAPI()
    app.include_router(routes.router)
    app.state.workflow = workflow
    return app


def test_ask_timeout_ends_with_done_and_releases_resources():
    closed = []
    with (
        patch.object(routes, "HEARTBEAT_INTERVAL_SECONDS", 0.01),
        patch.object(defaults, "ASK_TIMEOUT_SECONDS", 0.02),
    ):
        client = TestClient(_app(_SlowWorkflow(delay=0.2, closed=closed)))
        with client.stream("POST", "/ask", json={"question": "q"}) as response:
            assert response.status_code == 200
            body = "".join(response.iter_text())
    assert "data: [DONE]" in body
    assert closed == [True]


def test_workflow_config_carries_explicit_recursion_limit():
    class _ProbeWorkflow:
        def __init__(self):
            self.config = None

        def astream(self, state, *, stream_mode, config=None):
            self.config = config

            async def _gen():
                if False:  # pragma: no cover - 立刻结束，只验证配置透传
                    yield {}

            return _gen()

    wf = _ProbeWorkflow()

    async def _collect():
        return [c async for c in routes._event_stream(wf, initial_state(question="q"))]

    body = "".join(asyncio.run(_collect()))
    assert wf.config == {"recursion_limit": defaults.WORKFLOW_RECURSION_LIMIT}
    assert "data: [DONE]" in body


class _LLM:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = 0

    async def invoke_text(self, system_prompt, user_input):
        self.calls += 1
        return "ok" if self.ok else ""


def _degraded_ctx(*, ok=True, expired=True):
    llm = _LLM(ok)
    age = defaults.STARTUP_DEGRADED_TTL_SECONDS + 1 if expired else 0
    ctx = SimpleNamespace(
        startup_degraded={"INT_LLM": time.monotonic() - age},
        intention_llm=llm,
        answer_llm=llm,
        exec_llm=llm,
    )
    return ctx, llm


def test_ready_degraded_snapshot_is_not_reprobed_before_ttl():
    ctx, llm = _degraded_ctx(expired=False)
    assert asyncio.run(routes._refresh_startup_degraded(ctx)) == ["INT_LLM"]
    assert llm.calls == 0


def test_ready_degraded_snapshot_self_heals_after_ttl():
    ctx, llm = _degraded_ctx(ok=True, expired=True)
    assert asyncio.run(routes._refresh_startup_degraded(ctx)) == []
    assert llm.calls == 1
    assert ctx.startup_degraded == {}


def test_ready_degraded_snapshot_refreshes_ttl_on_failed_reprobe():
    ctx, llm = _degraded_ctx(ok=False, expired=True)
    before = ctx.startup_degraded["INT_LLM"]
    assert asyncio.run(routes._refresh_startup_degraded(ctx)) == ["INT_LLM"]
    assert llm.calls == 1
    assert ctx.startup_degraded["INT_LLM"] > before


def test_clock_is_the_only_now_source():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app"
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "clock.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "datetime.now()" in line and not line.lstrip().startswith(("#", '"', "'")):
                offenders.append(f"{path}:{lineno}")
    assert offenders == []
