"""应用依赖容器。

所有服务在 ``AppContext.__post_init__`` 一处装配，由 lifespan 统一创建与关闭，
工作节点通过参数注入依赖。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx
from loguru import logger

from app.agents.gateway import AgentGateway
from app.agents.runner import ExecutorAgentRunner
from app.core.llm_governance import GovernanceCallbackHandler
from app.core.settings import LLMCallSettings, Settings, settings
from app.data_acquisition.party_interfaces.gbase import GBasePool
from app.data_acquisition.party_interfaces.info_query import InfoQueryService
from app.data_acquisition.party_interfaces.nengkai.client import NengkaiClient, set_shared_client
from app.data_acquisition.vector_retrieval.client import RAGService
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService
from app.infrastructure.http import create_async_client
from app.infrastructure.llm import (
    CircuitBreaker,
    LLMCallConfig,
    LLMRateLimiter,
    LLMService,
    ResponseCache,
)
from app.infrastructure.redis_client import RedisClient, redis_client
from app.services.answer_generation import AnswerGenerationService
from app.services.attachment_data_extraction import AttachmentDataExtractService
from app.services.attachment_judge import AttachmentJudgeService
from app.services.candidate_selection import CandidateSelectionService
from app.services.get_similar_qa import GetSimilarQAService
from app.services.preprocess_query import PreprocessQueryService
from app.services.qa_matching import QAMatchingService
from app.services.redirection import RedirectionService
from app.services.rule_match import RuleMatchService
from app.services.skip_connection import SkipConnectionService
from app.services.stuff_matched_qa import StuffMatchedQAService


def _llm(
    group,
    call_cfg: LLMCallSettings,
    *,
    limiter: LLMRateLimiter,
    cache: ResponseCache,
    callbacks=None,
    breaker=None,
) -> LLMService:
    return LLMService(
        base_url=group.base_url,
        model=group.model_name,
        api_key=group.api_key,
        temperature=group.temperature,
        config=LLMCallConfig(
            timeout=call_cfg.timeout,
            stream_read_timeout=call_cfg.stream_read_timeout,
            max_retries=call_cfg.max_retries,
            retry_backoff_base=call_cfg.retry_backoff_base,
            retry_backoff_max=call_cfg.retry_backoff_max,
            retry_jitter=call_cfg.retry_jitter,
            max_tokens=call_cfg.max_tokens,
            rpm=call_cfg.rpm,
            tpm=call_cfg.tpm,
            cache_enabled=call_cfg.cache_enabled,
            cache_ttl=call_cfg.cache_ttl,
            cache_max_entries=call_cfg.cache_max_entries,
            content_retries=call_cfg.content_retries,
            cb_failure_threshold=call_cfg.cb_failure_threshold,
            cb_recovery_timeout=call_cfg.cb_recovery_timeout,
            cb_half_open_max=call_cfg.cb_half_open_max,
            structured_prompt_hint=call_cfg.structured_prompt_hint,
        ),
        limiter=limiter,
        cache=cache,
        callbacks=callbacks,
        breaker=breaker,
    )


@dataclass
class AppContext:
    """一次应用生命周期内共享的全部依赖。"""

    settings: Settings = field(default_factory=lambda: settings)

    intention_llm: LLMService = field(init=False)
    answer_llm: LLMService = field(init=False)
    exec_llm: LLMService = field(init=False)
    llm_limiter: LLMRateLimiter = field(init=False)
    llm_cache: ResponseCache = field(init=False)

    skip_connection: SkipConnectionService = field(init=False)
    stuff_matched_qa: StuffMatchedQAService = field(init=False)
    is_spec_answer: RuleMatchService = field(init=False)
    rule_match: RuleMatchService = field(init=False)
    attachment_data_extraction: AttachmentDataExtractService = field(init=False)
    preprocess_query: PreprocessQueryService = field(init=False)
    rag: RAGService = field(init=False)
    retrieved_add: RetrievedAddService = field(init=False)
    candidate_selection: CandidateSelectionService = field(init=False)
    get_similar_qa: GetSimilarQAService = field(init=False)
    qa_matching: QAMatchingService = field(init=False)
    info_query: InfoQueryService = field(init=False)
    redirection: RedirectionService = field(init=False)
    answer_generation: AnswerGenerationService = field(init=False)
    attachment_judge: AttachmentJudgeService = field(init=False)
    exec_agent: ExecutorAgentRunner = field(init=False)
    agent_gateway: AgentGateway = field(init=False)

    redis: RedisClient = field(init=False)
    gbase: GBasePool = field(init=False)
    http: httpx.AsyncClient = field(init=False)

    def __post_init__(self) -> None:
        call_cfg = self.settings.LLM_CALL
        # 主端点与备用端点共享同一份额度与缓存，避免「切备用 = 额度翻倍」
        self.llm_limiter = LLMRateLimiter(call_cfg.rpm, call_cfg.tpm)
        self.llm_cache = ResponseCache(
            enabled=call_cfg.cache_enabled,
            ttl=call_cfg.cache_ttl,
            max_entries=call_cfg.cache_max_entries,
        )
        llm_int = _llm(
            self.settings.INT_LLM, call_cfg,
            limiter=self.llm_limiter, cache=self.llm_cache,
        )
        llm_ans = _llm(
            self.settings.ANS_LLM, call_cfg,
            limiter=self.llm_limiter, cache=self.llm_cache,
        )
        # EXEC_LLM 与主/备端点共享同一份额度与缓存，并用显式 breaker 把
        # 治理回调与 LLMService 绑到同一个熔断实例上。
        exec_group = self.settings.EXEC_LLM
        exec_breaker = CircuitBreaker(
            failure_threshold=call_cfg.cb_failure_threshold,
            recovery_timeout=call_cfg.cb_recovery_timeout,
            half_open_max=call_cfg.cb_half_open_max,
        )
        exec_callback = GovernanceCallbackHandler(
            limiter=self.llm_limiter,
            breaker=exec_breaker,
            cache=self.llm_cache,
            model=exec_group.model_name,
            endpoint=exec_group.base_url,
        )
        llm_exec = _llm(
            exec_group, call_cfg,
            limiter=self.llm_limiter, cache=self.llm_cache,
            breaker=exec_breaker, callbacks=[exec_callback],
        )
        for label, primary, group in (
            ("INT_LLM", llm_int, self.settings.INT_LLM),
            ("ANS_LLM", llm_ans, self.settings.ANS_LLM),
            ("EXEC_LLM", llm_exec, exec_group),
        ):
            if group.has_fallback:
                primary.set_fallback(
                    _llm(
                        group.fallback_group(), call_cfg,
                        limiter=self.llm_limiter, cache=self.llm_cache,
                    )
                )
                logger.info("{} 已装配备用 LLM 端点：{}", label, group.fallback_model_name)
            elif group.fallback_partial:
                logger.warning(
                    "{} 备用端点配置不完整（需 BASE_URL / API_KEY / MODEL_NAME 三项齐全），已忽略",
                    label,
                )

        self.http = create_async_client()
        self.gbase = GBasePool(self.settings.GBASE, db_name=self.settings.GBASE.db)
        self.intention_llm = llm_int
        self.answer_llm = llm_ans
        self.exec_llm = llm_exec

        # 能开客户端与 KQS 既有 nengkai/ 薄适配函数合流：共享 http，不新建连接池
        set_shared_client(NengkaiClient(self.http, self.settings))

        self.skip_connection = SkipConnectionService()
        self.stuff_matched_qa = StuffMatchedQAService()
        self.rule_match = RuleMatchService()
        self.is_spec_answer = self.rule_match
        self.attachment_data_extraction = AttachmentDataExtractService()
        self.preprocess_query = PreprocessQueryService(llm_int)
        self.rag = RAGService(client=self.http)
        self.retrieved_add = RetrievedAddService()
        self.candidate_selection = CandidateSelectionService(llm_int)
        self.get_similar_qa = GetSimilarQAService()
        self.qa_matching = QAMatchingService(llm_int)
        self.info_query = InfoQueryService(llm_int, gbase=self.gbase)
        self.redirection = RedirectionService()
        self.answer_generation = AnswerGenerationService(llm_ans)
        self.attachment_judge = AttachmentJudgeService()

        self.agent_gateway = AgentGateway(
            settings=self.settings,
            rag=self.rag,
            zc=self.info_query.zc_client,
            nk=self.info_query.nk_client,
        )
        self.exec_agent = ExecutorAgentRunner(llm_exec, self.agent_gateway, self.settings)

        self.redis = redis_client

    async def startup(self) -> None:
        """建立连接并按配置做一次 LLM 预热。"""
        logger.info("正在初始化 GBase 连接池…")
        await self.gbase.connect()
        if self.settings.WARMUP_ON_STARTUP:
            # 三个客户端的预热互不依赖，并发执行以缩短启动耗时；
            # 走公共 API，使预热同样受超时/重试/限流/缓存与调用日志覆盖。
            int_cfg, ans_cfg, exec_cfg = (
                self.settings.INT_LLM, self.settings.ANS_LLM, self.settings.EXEC_LLM
            )
            try:
                await asyncio.gather(
                    self.intention_llm.invoke_text("连通性预热", "你好"),
                    self.answer_llm.invoke_text("连通性预热", "你好"),
                    self.exec_llm.invoke_text("连通性预热", "你好"),
                )
            except Exception as exc:
                logger.opt(exception=exc).error(
                    "LLM 客户端预热失败 | 输入=你好 | "
                    "INT_LLM 模型={} 端点={} | ANS_LLM 模型={} 端点={} | "
                    "EXEC_LLM 模型={} 端点={} | {}: {}".format(
                        int_cfg.model_name, int_cfg.base_url,
                        ans_cfg.model_name, ans_cfg.base_url,
                        exec_cfg.model_name, exec_cfg.base_url,
                        type(exc).__name__, exc,
                    )
                )
                raise
            logger.info("LLM 客户端预热完成")

    async def aclose(self) -> None:
        """按创建的逆序释放资源，任一失败不影响其余清理。"""
        self.llm_cache.clear()
        for label, coro in (
            ("智策中枢客户端", self.info_query.close()),
            ("HTTP / RAG 客户端", self.http.aclose()),
            ("Redis 连接池", self.redis.close()),
            ("GBase 连接池", self.gbase.close()),
        ):
            try:
                await coro
                logger.info("{}已关闭", label)
            except Exception as exc:  # noqa: BLE001 - 清理阶段必须尽力而为
                logger.warning("关闭{}失败: {}", label, exc)
