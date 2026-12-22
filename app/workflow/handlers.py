"""节点业务处理函数：只描述「算什么」，不关心计时、事件与异常包装。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langgraph.config import get_stream_writer
from loguru import logger

from app.agents.event_adapter import EventAdapter
from app.core.messages import ATTACHMENT_FAILED, NO_MATCH, OUT_OF_SCOPE
from app.core.stream_events import (
    MULTI_API_INTERFACE,
    attachment_judge_event,
    emit,
    emit_match_info,
    emit_processing,
)
from app.core.tasks import set_time_info, spawn, take_time_info
from app.core.tracing import request_id
from app.domain.names import NodeName as N
from app.domain.state import GraphState
from app.infrastructure.phone import extract_first_phone, is_valid_phone

if TYPE_CHECKING:
    from app.bootstrap import AppContext

StatePatch = dict[str, Any]


async def skip_connection(state: GraphState, ctx: AppContext) -> StatePatch:
    history_id = state.get("history_id")
    if not history_id:
        return {}
    return await ctx.skip_connection.handle_historical_state(history_id=history_id)


async def stuff_matched_qa(state: GraphState, ctx: AppContext) -> StatePatch:
    return await ctx.stuff_matched_qa.stuff_matched_qa(
        retrieved_qa=state.get("retrieved_qa") or [],
        candidate_qa=state.get("candidate_qa") or [],
        last_matched_qa=state.get("last_matched_qa") or [],
        history_id=state.get("history_id"),
    )


async def is_spec_answer(state: GraphState, ctx: AppContext) -> StatePatch:
    keyword = await ctx.rule_match.spec_answer_keyword(
        user_query=state["original_question"]
    )
    if keyword:
        # 过程日志：写明命中了哪个停止匹配关键词，以及为何直接跳到答案生成。
        # 与 candidate_select / get_similar_qa 的过程日志同一形状，判断依据不入 GraphState。
        emit_processing(
            get_stream_writer(), "logs", N.IS_SPEC_ANSWER,
            f"因命中停止匹配关键词: {keyword}，跳过后续检索直接进入答案生成",
            rid=request_id(),
        )
    return {"final_answer": OUT_OF_SCOPE if keyword else "", "error": ""}


async def attachment_data_extract(state: GraphState, ctx: AppContext) -> StatePatch:
    file_ids = state.get("file_id_list")
    if not file_ids:
        return {"final_answer": "", "error": ""}

    result = await ctx.attachment_data_extraction.attachment_data_extract(
        file_id_list=file_ids
    )
    if result["status"]:
        return {"final_answer": "", "additional_info": result["msg"], "error": ""}
    return {"final_answer": ATTACHMENT_FAILED, "error": ""}


async def preprocess_query(state: GraphState, ctx: AppContext) -> StatePatch:
    service = ctx.preprocess_query
    question = state["original_question"]
    additional_info = state.get("additional_info")

    # 一次结构化 LLM 调用同时完成清洗 / 摘要 / 要素 / 编码 / 附件判断；
    # 正则类抽取不调用模型，直接叠加。
    extracted = await service.extract_all(question, additional_info)

    # 附件是报错信息时，用抽取出的报错正文替换提问再清洗一轮（仍是一次调用）。
    # skip_question_rewrite 保证第二轮不再改写提问、不再重复判断附件。
    if (
        additional_info
        and extracted["is_error_attachment"]
        and extracted["error_message"]
    ):
        logger.info("识别到报错附件，使用报错正文替换原始问题")
        extracted = await service.extract_all(
            extracted["error_message"],
            additional_info,
            skip_question_rewrite=True,
        )

    original_question = extracted["original_question"]
    minimal_question = extracted["minimal_question"]
    cleaned_question = extracted["cleaned_question"]
    extracted_info = dict(extracted["extracted_info"])

    extracted_info["errinfo"] = await service.extract_err_info(question, additional_info)
    extracted_info["inv_id"] = await service.extract_inv_id(question, additional_info)
    extracted_info["prodname"] = await service.extract_prodname(question, additional_info)

    # 号码口径：模型结果优先、文本正则兜底、Redis 历史仅在本轮无号码时回退
    session_id = state.get("session_id")
    phone_list = extracted_info.get("phone", [])
    if not isinstance(phone_list, list):
        phone_list = [phone_list] if phone_list else []

    text_phone = extract_first_phone(original_question)
    cached_phone = text_phone
    for candidate in phone_list:
        if is_valid_phone(candidate):
            cached_phone = candidate
            break

    phone_from_redis = False
    if not cached_phone and session_id:
        try:
            redis_phone = await ctx.redis.get(session_id)
            if redis_phone and is_valid_phone(str(redis_phone)):
                cached_phone = str(redis_phone)
                phone_from_redis = True
                logger.info("本轮未抽到号码，从 Redis 命中 session_id={} 的号码", session_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("从 Redis 读取 session_id={} 的号码失败: {}", session_id, exc)

    if cached_phone:
        extracted_info["phone"] = [cached_phone]
        if session_id and not phone_from_redis:
            try:
                await ctx.redis.set(session_id, cached_phone)
            except Exception as exc:  # noqa: BLE001
                logger.error("更新 Redis 号码映射失败: {}", exc)
    else:
        extracted_info["phone"] = []
        logger.warning("本轮未提取到号码，且无可用 Redis 历史映射")

    # 时间解析 LLM 只依赖本节点产出的 original_question / extracted_info.time /
    # create_time，不依赖检索、候选筛选与 QA 匹配结果。这里启动后台任务，使其与
    # rag_query / candidate_select / qa_match 重叠执行，由 info_query 节点收割。
    # 句柄只写入 core.tasks 的请求级 contextvars 槽，不进入 GraphState：
    # 状态保持为可序列化纯数据，任务回收仍由 cancel_request_tasks() 统一负责。
    # 无 time 描述时不发起 LLM 调用；
    # /getSimilarQA 只到 get_similar_qa 节点就结束，不会进入 info_query，也不预取。
    if extracted_info.get("time") and not state.get("just_get_similar_qa"):
        async def _prefetch_time_info() -> dict | None:
            try:
                return await ctx.info_query.parameters.parse_time_range(
                    ctx.info_query.llm_client,
                    original_question,
                    dict(extracted_info),
                    state.get("create_time"),
                )
            except Exception as exc:  # noqa: BLE001 - 预取失败时由 info_query 本地兜底重算
                logger.warning("时间范围预取失败，info_query 将回退本地解析: {}", exc)
                return None

        set_time_info(spawn(_prefetch_time_info()))

    return {
        "original_question": original_question,
        "minimal_question": minimal_question,
        "cleaned_question": cleaned_question,
        "extracted_info": extracted_info,
        "cached_phone": cached_phone,
    }


async def rag_query(state: GraphState, ctx: AppContext) -> StatePatch:
    retrieved = await ctx.rag.query(
        state["cleaned_question"],
        state["minimal_question"],
        state.get("region_num"),
        state.get("include_999", True),
    )
    return {
        "retrieved_qa": retrieved,
        "final_answer": None if retrieved else NO_MATCH,
    }


async def candidate_select(state: GraphState, ctx: AppContext) -> StatePatch:
    question = state["original_question"]

    enriched, recall_reasons = await ctx.retrieved_add.add_retrieved_with_reasons(
        user_query=question, retrieved_qa=state.get("retrieved_qa") or []
    )
    rule_filtered, rule_excluded_reasons = await ctx.rule_match.rule_match_with_reasons(
        user_query=question, retrieved_qa=enriched
    )
    after_del, filtered_reasons = await ctx.candidate_selection.del_candidates(
        question, rule_filtered
    )
    # 过程日志：召回补回链路 + 规则过滤阶段的排除原因，逐条保持原事件形状，
    # 由本节点统一写入 custom stream（服务层不直接依赖 stream）。
    writer = get_stream_writer()
    for reason in [*recall_reasons, *rule_excluded_reasons]:
        emit_processing(writer, "logs", N.CANDIDATE_SELECT, reason, rid=request_id())
    # 过程日志：「过滤结果」事件按同一形状交由 custom stream 输出。
    # 判断依据不入 GraphState（避免污染状态与下游节点），因此在这里单独发射。
    emit_processing(
        writer, "logs", N.CANDIDATE_SELECT,
        f"过滤结果：{filtered_reasons}", rid=request_id(),
    )
    selected, select_reasons = await ctx.candidate_selection.select_candidates_with_reasons(
        question,
        state["cleaned_question"],
        state["minimal_question"],
        after_del,
    )
    # 过程日志：LLM 择优的丢弃 / 截断原因与选中理由汇总。
    for reason in select_reasons:
        emit_processing(writer, "logs", N.CANDIDATE_SELECT, reason, rid=request_id())
    return {
        # 显式写回补回后的检索结果：LangGraph 做状态快照 / checkpoint 时语义依然正确。
        # retrieved_qa 不在本节点的 emit 白名单内，SSE logs 事件形状不变。
        "retrieved_qa": enriched,
        "candidate_qa": selected,
        "final_answer": None if selected else OUT_OF_SCOPE,
    }


async def get_similar_qa(state: GraphState, ctx: AppContext) -> StatePatch:
    skip_reasons = await ctx.get_similar_qa.get_similar_qa(
        retrieved_qa=state.get("retrieved_qa") or [],
        candidate_qa=state.get("candidate_qa") or [],
    )
    writer = get_stream_writer()
    for reason in skip_reasons:
        emit_processing(writer, "logs", N.GET_SIMILAR_QA, reason, rid=request_id())
    return {"error": ""}


async def qa_match(state: GraphState, ctx: AppContext) -> StatePatch:
    return await ctx.qa_matching.match_qa(
        original_question=state["original_question"],
        cleaned_question=state["cleaned_question"],
        minimal_question=state["minimal_question"],
        retrieved_qa=state.get("retrieved_qa") or [],
        candidate_qa=state.get("candidate_qa") or [],
    )


async def info_query(state: GraphState, ctx: AppContext) -> StatePatch:
    extracted_info = dict(state.get("extracted_info") or {})
    cached_phone = (state.get("cached_phone") or "").strip()
    if cached_phone:
        extracted_info["phone"] = [cached_phone]

    # 收割 preprocess_query 启动的时间解析预取任务（请求级 contextvars 槽）。
    # 历史快捷路径（skip_connection → stuff_matched_qa）不经过 preprocess_query，
    # 槽为空时 time_info=None，enrich_qa_with_info 会本地解析。
    prefetched_time_info = None
    task = take_time_info()
    if task is not None:
        try:
            prefetched_time_info = await task
        except Exception as exc:  # noqa: BLE001 - 预取异常一律回退本地解析
            logger.warning("时间范围预取结果不可用，回退本地解析: {}", exc)
            prefetched_time_info = None

    matched_qa = state.get("matched_qa")
    updated, zc_params, nk_params, resolved_phone = await ctx.info_query.enrich_qa_with_info(
        original_question=state.get("original_question"),
        qa_list=matched_qa,
        index_key="matched_index",
        retrieved_qa=state.get("retrieved_qa") or [],
        extracted_info=extracted_info,
        region_num=state.get("region_num"),
        user_id=state.get("user_id"),
        session_id=state.get("session_id"),
        create_time=state.get("create_time"),
        cached_phone=cached_phone,
        time_info=prefetched_time_info,
    )
    if resolved_phone:
        extracted_info["phone"] = [resolved_phone]
    return {
        "matched_qa": updated,
        "zc_query_parameter": zc_params,
        "nk_query_parameter": nk_params,
        "cached_phone": resolved_phone,
        "extracted_info": extracted_info,
        "after_info_query": True,
        "error": None,
    }


async def redirection(state: GraphState, ctx: AppContext) -> StatePatch:
    cached_phone = state.get("cached_phone") or "无缓存电话"
    access_key = await ctx.redirection.redirection(
        redirection_uri=state.get("redirection_uri", ""),
        matched_qa_list=state.get("matched_qa") or [],
        session_id=state.get("session_id", ""),
        cached_phone=cached_phone,
    )
    return {"access_key": access_key, "cached_phone": cached_phone}


async def answer_generation(state: GraphState, ctx: AppContext) -> StatePatch:
    final_answer, access_key, attachment_exists = await ctx.answer_generation.generate_answer(
        original_question=state["original_question"],
        additional_info=state.get("additional_info"),
        matched_qa_list=state.get("matched_qa") or [],
        retrieved_qa_list=state.get("retrieved_qa") or [],
        final_answer=state.get("final_answer"),
        cached_phone=state.get("cached_phone"),
    )
    return {
        "final_answer": final_answer,
        "access_key": access_key,
        "attachment_exists": attachment_exists,
    }


async def attachment_judge(state: GraphState, ctx: AppContext) -> StatePatch:
    show_attachment = await ctx.attachment_judge.attachment_judge(
        attachment_exists=state.get("attachment_exists", False),
        final_answer=state.get("final_answer"),
    )
    emit(
        get_stream_writer(),
        attachment_judge_event(state.get("access_key", ""), show_attachment),
    )
    return {"show_attachment": show_attachment}


async def multi_api(state: GraphState, ctx: AppContext) -> StatePatch:
    """在节点内直接跑 Executor Agent（单张编译图、无 HTTP 边界）。

    - main_sop / sop_cache 由本轮检索结果构造，缺失时按 KAS integrate_info
      的早退语义返回 OUT_OF_SCOPE；
    - 主备选择、熔断记账与首事件前失败补切由 GovernanceMiddleware 在
      ``awrap_model_call`` 内完成，节点层不触碰 breaker；
    - 所有事件经 EventAdapter 翻成冻结的 /ask 事件形状；
    - 首个 answer_chunk 之前先发一条 messages 命中信息（知识ID / 多接口 / 缓存电话），
      与普通分支的 answer_generation 共用同一构造口径。
    """
    agent_input = ctx.exec_agent.build_agent_input(state)
    if not agent_input["main_sop"]:
        return {"final_answer": OUT_OF_SCOPE, "needs_redirection": False, "redirection_uri": ""}

    writer = get_stream_writer()
    matched_qa = state.get("matched_qa") or []
    first_match = matched_qa[0] if matched_qa and isinstance(matched_qa[0], dict) else {}
    # 与普通分支一致：最终答案（answer_chunk）之前先发三项命中信息；
    # 多接口的「查询接口」固定展示为「多接口」，不查 api_code_extend。
    emit_match_info(
        writer,
        N.MULTI_API,
        access_key=first_match.get("access_key") or state.get("access_key"),
        api_code=MULTI_API_INTERFACE,
        cached_phone=state.get("cached_phone"),
        rid=request_id(),
    )

    adapter = EventAdapter(writer)
    try:
        async for mode, chunk in ctx.exec_agent.astream(agent_input):
            if not adapter.consume(mode, chunk):
                break
    finally:
        adapter.finish()
    return adapter.patch()
