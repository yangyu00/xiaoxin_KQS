"""HTTP 端点：只负责参数校验、状态构造与响应形态。"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger

from app.api.schemas import QuestionRequest, SearchRequest
from app.core import deadline as request_deadline
from app.core import defaults
from app.core.tasks import bind_request_tasks, cancel_request_tasks
from app.data_acquisition.vector_retrieval.models import SearchResponseData
from app.domain.state import GraphState, initial_state

router = APIRouter()

# 长时间无节点事件时（如等待慢上游 / LLM 首包）发一行 SSE 注释保持链路活跃，
# 避免反向代理按 idle timeout 掐断；注释行不会被前端当作业务事件解析。
HEARTBEAT_INTERVAL_SECONDS = 15.0
SERVICE_NAME = "knowledge-qa-system"

# 请求级并发槽：等待式信号量，超限排队而非 429；按 event loop 惰性重建，
# 避免 TestClient / 多 loop 场景把 Semaphore 绑到已关闭的 loop 上。
_REQUEST_SLOTS: asyncio.Semaphore | None = None
_SLOTS_LOOP: object = None


def _request_slots() -> asyncio.Semaphore:
    global _REQUEST_SLOTS, _SLOTS_LOOP
    loop = asyncio.get_running_loop()
    if _REQUEST_SLOTS is None or _SLOTS_LOOP is not loop:
        _REQUEST_SLOTS = asyncio.Semaphore(defaults.MAX_CONCURRENT_REQUESTS)
        _SLOTS_LOOP = loop
    return _REQUEST_SLOTS


def _workflow_config() -> dict:
    """显式给出 LangGraph 递归上限，避免异常路由绕圈时依赖框架默认值。"""
    return {"recursion_limit": defaults.WORKFLOW_RECURSION_LIMIT}


def _workflow(request: Request):
    return request.app.state.workflow


async def _event_stream(workflow, state: GraphState) -> AsyncIterator[str]:
    slots = _request_slots()
    await slots.acquire()
    # 一处绑定端到端预算；LLM / 附件 / Agent 各层用 capped() 读到同一份剩余时间。
    request_deadline.bind_deadline(defaults.ASK_TIMEOUT_SECONDS)
    stream = None
    pending: asyncio.Task | None = None
    try:
        stream = workflow.astream(
            state, stream_mode="custom", config=_workflow_config()
        )
        iterator = stream.__aiter__()
        while True:
            # 端到端上限只在「等待下一个事件」的间隙判定：到点正常发 [DONE]
            # 收尾，不抛异常、不改事件形状、不引入跨 yield 的取消。
            remaining = request_deadline.remaining() or 0.0
            if remaining <= 0:
                logger.warning(
                    "/ask 端到端超时（{}s），正常收尾", defaults.ASK_TIMEOUT_SECONDS
                )
                yield "data: [DONE]\n\n"
                return
            if pending is None:
                pending = asyncio.create_task(iterator.__anext__())
            done, _ = await asyncio.wait(
                {pending}, timeout=min(HEARTBEAT_INTERVAL_SECONDS, remaining)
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
        if stream is not None:
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception as exc:  # noqa: BLE001 - 清理阶段尽力而为
                    logger.debug("关闭工作流流失败: {}", exc)
        cancelled = await cancel_request_tasks()
        if cancelled:
            logger.debug("请求结束，回收 {} 个后台任务", cancelled)
        request_deadline.clear_deadline()
        slots.release()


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
    slots = _request_slots()
    await slots.acquire()
    request_deadline.bind_deadline(defaults.GET_SIMILAR_QA_TIMEOUT_SECONDS)

    async def _collect() -> None:
        nonlocal results
        stream = _workflow(request).astream(
            state, stream_mode="custom", config=_workflow_config()
        )
        try:
            async for event in stream:
                if isinstance(event, dict) and event.get("type") == "get_similar_qa":
                    results = event.get("search_results", [])
        finally:
            aclose = getattr(stream, "aclose", None)
            if aclose is not None:
                try:
                    await aclose()
                except Exception as exc:  # noqa: BLE001 - 清理阶段尽力而为
                    logger.debug("关闭相似QA工作流流失败: {}", exc)

    try:
        # 非流式接口无 SSE 心跳，改由端到端上限收尾，避免慢上游把请求永久挂住。
        await asyncio.wait_for(
            _collect(),
            timeout=request_deadline.capped(defaults.GET_SIMILAR_QA_TIMEOUT_SECONDS),
        )
    except TimeoutError:
        # 保留已收集到的结果，响应模型与字段形状不变。
        logger.warning(
            "/getSimilarQA 端到端超时（{}s），返回已收集结果",
            defaults.GET_SIMILAR_QA_TIMEOUT_SECONDS,
        )
    finally:
        cancelled = await cancel_request_tasks()
        if cancelled:
            logger.debug("相似QA 请求结束，回收 {} 个后台任务", cancelled)
        request_deadline.clear_deadline()
        slots.release()

    elapsed_ms = (time.perf_counter() - started) * 1000
    return SearchResponseData(
        query=payload.query,
        results=results,
        total=len(results),
        search_time_ms=round(elapsed_ms, 2),
    )


_DEGRADED_CLIENT_ATTRS = {
    "INT_LLM": "intention_llm",
    "ANS_LLM": "answer_llm",
}


async def _refresh_startup_degraded(ctx) -> list[str]:
    """启动期预热降级的 TTL 自愈：到期后按标签做一次轻量重探，成功即清除。

    不每次 /ready 都探 LLM（会变成上游压测）：只有 TTL 到期的标签才重探一次，
    并带短超时避免慢上游拖住编排系统的健康检查；失败则刷新时间戳等待下个 TTL。
    """
    degraded = getattr(ctx, "startup_degraded", None)
    if not isinstance(degraded, dict) or not degraded:
        return list(degraded or [])

    now = time.monotonic()
    expired = [
        label for label, recorded_at in degraded.items()
        if now - recorded_at >= defaults.STARTUP_DEGRADED_TTL_SECONDS
    ]
    if expired:
        tasks: dict[str, asyncio.Task] = {}
        for label in expired:
            client = getattr(ctx, _DEGRADED_CLIENT_ATTRS.get(label, ""), None)
            if client is not None:
                tasks[label] = asyncio.create_task(client.invoke_text("连通性重探", "你好"))
        if tasks:
            try:
                async with asyncio.timeout(defaults.STARTUP_REPROBE_TIMEOUT_SECONDS):
                    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
            except TimeoutError:
                results = [TimeoutError("重探超时")] * len(tasks)
            for label, result in zip(tasks, results, strict=False):
                if not isinstance(result, BaseException) and result:
                    degraded.pop(label, None)
                    logger.info("启动期降级标签 {} 重探成功，/ready 自动恢复", label)
                else:
                    degraded[label] = time.monotonic()  # 刷新 TTL，等待下个周期
    return list(degraded)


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
    # 启动期两组 LLM 端点预热失败不阻断进程，但必须体现到就绪状态，
    # 否则编排系统会把「上游还没恢复」的实例接入流量。
    # 不每次 /ready 实时探测 LLM：只在降级快照 TTL 到期时按标签重探一次，
    # 成功自动清除、失败刷新时间戳（见 _refresh_startup_degraded）。
    # GBase 则走 checks.gbase 的实时 probe（含惰性重连），可自动恢复。
    startup_degraded = await _refresh_startup_degraded(ctx)
    # 各端点唯一治理状态机的统一观测：普通生成链路与 Agent 链路共用 ANS 主端点
    # 的实例，stale 为超期未成对票据数（只观测、不自动结算，见 AppContext）。
    governors = getattr(ctx, "governors", None)
    llm_governance: dict[str, dict] = {}
    if isinstance(governors, dict):
        for label, governor in governors.items():
            stats = governor.stats()
            llm_governance[label] = {**stats, "stale": len(governor.stale_keys())}
    # 治理票据的 TTL 回收刻意不做自动结算，这里给运维一个显式入口：
    # GET /ready?settle_stale=1 才执行副作用，默认 /ready 形状与语义完全不变。
    settle_requested = request.query_params.get("settle_stale") in ("1", "true")
    extra: dict = {}
    if settle_requested:
        settle = getattr(ctx, "settle_stale_governors", None)
        if settle is not None:
            settled = await settle()
            logger.info("显式回收超期治理票据 {} 条", settled)
            extra["stale_settled"] = settled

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
            "llm_governance": llm_governance,
            "llm_cache": ctx.llm_cache.stats(),
            **extra,
        },
    )
