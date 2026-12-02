import json
import time
from contextlib import asynccontextmanager
from typing import Optional, AsyncIterator, Dict, Any, List
from loguru import logger
from app.core.config import config
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.llm_clients import intention_llm_client, answer_llm_client
from app.services.rag_service import SearchResponseData
from app.utils.gbase import get_asyncDB2

gbase_db_pool = None
gbase_db_instance = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    global gbase_db_pool, gbase_db_instance
    logger.info("🚀 应用正在启动...")
    try:
        # --- 初始化 LLM 客户端 ---
        logger.info("🧠 正在检查 LLM 客户端...")
        health_check_response = await intention_llm_client.llm.ainvoke([("human", "你好")])
        logger.info("✅ 意图识别 LLM 客户端初始化成功")
        # 执行健康检查
        health_check_response = await answer_llm_client.llm.ainvoke([("human", "你好")])
        logger.info("✅ 回答润色 LLM 客户端初始化成功")

        # --- 初始化gbase数据库连接池 ---
        logger.info("💾 正在初始化gbase数据库连接池...")
        # GetAsyncDB2 返回 (pool, db_instance)
        gbase_db_pool, gbase_db_instance = await get_asyncDB2("opera")
        logger.info("✅ 数据库连接池初始化成功")

        yield
    except Exception as e:
        logger.critical(f"❌ 应用启动失败: {str(e)}")
        raise
    finally:
        logger.info("🧹 应用正在关闭，执行清理...")

        if gbase_db_instance:
            logger.info("💾 正在关闭gbase数据库连接池...")
            await gbase_db_instance.close()
            logger.info("✅ gbase数据库连接池已关闭")

        logger.info("👋 应用已关闭")


app = FastAPI(title="智能问答系统", version="1.0.0", lifespan=lifespan)
logger.remove()
logger.add("logs/app.log", rotation="500 MB")

from app.workflow.graph import compiled_workflow
from app.workflow.state import GraphState


@app.middleware("http")
async def log_requests(request: Request, call_next):
    logger.info(f"Request: {request.method} {request.url}")
    response = await call_next(request)
    logger.info(f"Response status: {response.status_code}")
    return response


class QuestionRequest(BaseModel):
    question: str
    history_id: Optional[str] = None
    file_id_list: Optional[List[str]] = None
    attachment: Optional[str] = None
    create_time: Optional[str] = None
    userId: Optional[str] = None
    region_num: Optional[str] = None
    include_999: bool = True
    session_id: Optional[str] = None


async def event_generator(workflow, initial_state):
    async for event in workflow.astream(initial_state, stream_mode="custom"):
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    yield "data: [DONE]\n\n"


@app.post("/ask")
async def ask_question_stream(request: QuestionRequest):
    logger.info(f"ask请求参数: {request.model_dump()}")

    """流式问答接口"""
    initial_state: GraphState = {
        "history_id": request.history_id,
        "file_id_list": request.file_id_list,
        "user_id": request.userId,
        "create_time": request.create_time,
        "session_id": request.session_id,
        "cached_phone": "",
        "region_num": request.region_num,
        "include_999": request.include_999,
        "just_get_similar_qa": False,
        "current_node": "",
        "original_question": request.question,
        "additional_info": request.attachment,
        "cleaned_question": "",
        "extracted_info": {},
        "retrieved_qa": [],
        "candidate_qa": [],
        "matched_qa": [],
        "last_matched_qa": [],
        "needs_redirection": False,
        "redirection_uri": None,
        "needs_info_query": False,
        "zc_query_parameter": {},
        "nk_query_parameter": {},
        "after_info_query": False,
        "attachment_exists": False,
        "show_attachment": False,
        "is_multi_api": False,
        "final_answer": None,
        "error": None,
        "node_durations": {},
        "total_duration": 0.0
    }

    return StreamingResponse(
        event_generator(compiled_workflow, initial_state),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


class SearchRequest(BaseModel):
    query: str = Field(..., description="搜索查询文本")
    region_num: Optional[str] = Field(None, description="区域编号")


@app.post("/getSimilarQA", response_model=SearchResponseData)
async def get_similar_qa(request: SearchRequest):
    logger.info(f"get_similar_qa请求参数: {request.model_dump()}")

    """流式问答接口"""
    initial_state: GraphState = {
        "user_id": "",
        "create_time": "",
        "session_id": "",
        "cached_phone": "",
        "region_num": request.region_num,
        "include_999": True,
        "just_get_similar_qa": True,
        "current_node": "",
        "original_question": request.query,
        "cleaned_question": "",
        "extracted_info": {},
        "retrieved_qa": [],
        "candidate_qa": [],
        "matched_qa": [],
        "last_matched_qa": [],
        "needs_redirection": False,
        "redirection_uri": None,
        "needs_info_query": False,
        "zc_query_parameter": {},
        "nk_query_parameter": {},
        "after_info_query": False,
        "attachment_exists": False,
        "show_attachment": False,
        "is_multi_api": False,
        "final_answer": None,
        "error": None,
        "node_durations": {},
        "total_duration": 0.0
    }

    search_results = []
    start_time = time.time()

    async for event in compiled_workflow.astream(initial_state, stream_mode="custom"):
        if "type" in event and event["type"] == "get_similar_qa":
            search_results = event.get("search_results", [])

    elapsed_time = (time.time() - start_time) * 1000

    return SearchResponseData(
        query=request.query,
        results=search_results,
        total=len(search_results),
        search_time_ms=round(elapsed_time, 2),
    )


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "knowledge-qa-system"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=config.API_HOST, port=config.API_PORT, reload=False, server_header=False)
