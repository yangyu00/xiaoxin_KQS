"""HTTP 端点：只负责参数校验、状态构造与响应形态。"""
from __future__ import annotations

import json
import time
from typing import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from loguru import logger

from app.api.schemas import QuestionRequest, SearchRequest
from app.data_acquisition.vector_retrieval.models import SearchResponseData
from app.domain.state import GraphState, initial_state

router = APIRouter()


def _workflow(request: Request):
    return request.app.state.workflow


async def _event_stream(workflow, state: GraphState) -> AsyncIterator[str]:
    async for event in workflow.astream(state, stream_mode="custom"):
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


@router.post("/ask")
async def ask_question_stream(payload: QuestionRequest, request: Request):
    """流式问答接口。"""
    logger.info("ask 请求参数: {}", payload.model_dump())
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
    state = initial_state(
        question=payload.query,
        region_num=payload.region_num,
        just_get_similar_qa=True,
    )
    results: list = []
    started = time.perf_counter()

    async for event in _workflow(request).astream(state, stream_mode="custom"):
        if isinstance(event, dict) and event.get("type") == "get_similar_qa":
            results = event.get("search_results", [])

    elapsed_ms = (time.perf_counter() - started) * 1000
    return SearchResponseData(
        query=payload.query,
        results=results,
        total=len(results),
        search_time_ms=round(elapsed_ms, 2),
    )


@router.get("/health")
async def health_check():
    return {"status": "healthy", "service": "knowledge-qa-system"}
