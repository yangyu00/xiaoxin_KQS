"""HTTP 端点：只负责参数校验、状态构造与响应形态。"""
from __future__ import annotations

import asyncio
import json
import time
from typing import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger

from app.api.schemas import QuestionRequest, SearchRequest
from app.core.tasks import bind_request_tasks, cancel_request_tasks
from app.data_acquisition.vector_retrieval.models import SearchResponseData
from app.domain.state import GraphState, initial_state

router = APIRouter()

# 长时间无节点事件时（如等待慢上游 / LLM 首包）发一行 SSE 注释保持链路活跃，
# 避免反向代理按 idle timeout 掐断；注释行不会被前端当作业务事件解析。
HEARTBEAT_INTERVAL_SECONDS = 15.0
SERVICE_NAME = "knowledge-qa-system"


def _workflow(request: Request):
    return request.app.state.workflow


async def _event_stream(workflow, state: GraphState) -> AsyncIterator[str]:
    stream = workflow.astream(state, stream_mode="custom")
    iterator = stream.__aiter__()
    pending: asyncio.Task | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(iterator.__anext__())
            done, _ = await asyncio.wait(
                {pending}, timeout=HEARTBEAT_INTERVAL_SECONDS
            )
            if not done:
                yield ": keep-alive\n\n"
                continue
            try:
                event = pending.result()
            except StopAsyncIteration:
                yield "data: [DONE]\n\n"
                return
            finally:
                pending = None
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        # 客户端断连 / 工作流异常 / 正常结束都走这里：取消在途取数，
        # 并回收本请求登记的所有后台预取任务，不留悬挂协程。
        if pending is not None:
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception as exc:  # noqa: BLE001 - 清理阶段尽力而为
                logger.debug("关闭工作流流失败: {}", exc)
        cancelled = await cancel_request_tasks()
        if cancelled:
            logger.debug("请求结束，回收 {} 个后台任务", cancelled)


@router.post("/ask")
async def ask_question_stream(payload: QuestionRequest, request: Request):
    """流式问答接口。"""
    logger.info("ask 请求参数: {}", payload.model_dump())
    bind_request_tasks()
    state = initial_state(
        question=payload.question,
        history_id=payload.history_id,
        file_id_list=payload.file_id_list,
        user_id=payload.user_id,
        create_time=payload.create_time,
        session_id=payload.session_id,
        attachment=payload.attachment,
        region_num=payload.region_num,
        include_999=payload.include_999,
    )
    return StreamingResponse(
        _event_stream(_workflow(request), state),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/getSimilarQA", response_model=SearchResponseData)
async def get_similar_qa(payload: SearchRequest, request: Request):
    """相似问题检索接口。"""
    logger.info("getSimilarQA 请求参数: {}", payload.model_dump())
    bind_request_tasks()
    state = initial_state(
        question=payload.query,
        region_num=payload.region_num,
        just_get_similar_qa=True,
    )
    results: list = []
    started = time.perf_counter()

    try:
        async for event in _workflow(request).astream(state, stream_mode="custom"):
            if isinstance(event, dict) and event.get("type") == "get_similar_qa":
                results = event.get("search_results", [])
    finally:
        cancelled = await cancel_request_tasks()
        if cancelled:
            logger.debug("相似QA 请求结束，回收 {} 个后台任务", cancelled)

    elapsed_ms = (time.perf_counter() - started) * 1000
    return SearchResponseData(
        query=payload.query,
        results=results,
        total=len(results),
        search_time_ms=round(elapsed_ms, 2),
    )


@router.get("/health")
async def health_check():
    """存活探针：只表示进程已起来，不探测任何外部依赖。"""
    return {"status": "healthy", "service": SERVICE_NAME}


@router.get("/ready")
async def readiness_check(request: Request):
    """就绪探针：检查启动期强依赖的实际连通性，并暴露治理状态。

    与 /health 分开，避免把「上游抖动」误判为「进程该被重启」；
    探测带短超时，不会因慢上游拖住编排系统的健康检查。
    """
    ctx = getattr(request.app.state, "context", None)
    if ctx is None:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "service": SERVICE_NAME,
                     "reason": "AppContext 尚未初始化"},
        )

    checks = {
        "gbase": await ctx.gbase.probe(),
        "redis": await ctx.redis.ping(),
    }
    # 启动期三个 LLM 预热失败不阻断进程，但必须体现到就绪状态，
    # 否则编排系统会把「上游还没恢复」的实例接入流量。
    # 不在这里实时探测 LLM：预热文本与配额/缓存共用，重复探活只会变成上游压测；
    # 该字段是启动期快照，不会自动清除，恢复后由编排方决定是否重启实例。
    # GBase 则走 checks.gbase 的实时 probe（含惰性重连），可自动恢复。
    startup_degraded = list(getattr(ctx, "startup_degraded", []))
    ready = all(checks.values()) and not startup_degraded
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "degraded",
            "service": SERVICE_NAME,
            "checks": checks,
            "startup": {"degraded": startup_degraded},
            "llm_rate_limit": ctx.llm_limiter.stats(),
            "agent_governance": ctx.governance.stats(),
            "llm_cache": ctx.llm_cache.stats(),
        },
    )
