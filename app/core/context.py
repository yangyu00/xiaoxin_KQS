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
from app.core.settings import LLMCallSettings, Settings
from app.data_acquisition.party_interfaces.gbase import GBasePool
from app.data_acquisition.party_interfaces.info_query import InfoQueryService
from app.data_acquisition.party_interfaces.nengkai.client import NengkaiClient
from app.data_acquisition.vector_retrieval.client import RAGService
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService
from app.infrastructure.http import aclose_shared_client, get_shared_client
from app.infrastructure.llm import (
    CircuitBreaker,
    LLMCallConfig,
    LLMRateLimiter,
    LLMService,
    ResponseCache,
)
from app.infrastructure.minio_client import MinioTools
from app.infrastructure.redis_client import RedisClient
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

    # 必填：唯一装配点由 lifespan 传入配置视图
    settings: Settings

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
    minio: MinioTools = field(init=False)
    nengkai: NengkaiClient = field(init=False)
    gbase: GBasePool = field(init=False)
    http: httpx.AsyncClient = field(init=False)
    governance: GovernanceCallbackHandler = field(init=False)

    def __post_init__(self) -> None:
        call_cfg = self.settings.LLM_CALL
        # 主端点与备用端点共享同一份额度与缓存，避免「切备用 = 额度翻倍」
        self.llm_limiter = LLMRateLimiter(
            call_cfg.rpm, call_cfg.tpm, max_wait=call_cfg.rate_limit_max_wait
        )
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
        # 备用 agent 必须自带独立 breaker 与治理回调：它与主 agent 共享 limiter / cache，
        # 但成败只记在备用 breaker 上。否则备用端点成功会误闭合主端点熔断，
        # 或备用链路完全脱离配额、熔断与调用日志。
        exec_fallback_breaker = CircuitBreaker(
            failure_threshold=call_cfg.cb_failure_threshold,
            recovery_timeout=call_cfg.cb_recovery_timeout,
            half_open_max=call_cfg.cb_half_open_max,
        )
        exec_fallback_callback = GovernanceCallbackHandler(
            limiter=self.llm_limiter,
            breaker=exec_fallback_breaker,
            cache=self.llm_cache,
            model=exec_group.fallback_model_name,
            endpoint=exec_group.fallback_base_url,
            label="EXEC_LLM_FALLBACK",
        )
        for label, primary, group in (
            ("INT_LLM", llm_int, self.settings.INT_LLM),
            ("ANS_LLM", llm_ans, self.settings.ANS_LLM),
            ("EXEC_LLM", llm_exec, exec_group),
        ):
            if group.has_fallback:
                # executor 的备用端点会经 create_agent 直接跑 agent 链路，
                # 治理回调必须挂在它构造出的 ChatOpenAI 上，不能靠 LLMService 自检。
                fallback_kwargs = (
                    {"breaker": exec_fallback_breaker, "callbacks": [exec_fallback_callback]}
                    if label == "EXEC_LLM" else {}
                )
                primary.set_fallback(
                    _llm(
                        group.fallback_group(), call_cfg,
                        limiter=self.llm_limiter, cache=self.llm_cache,
                        **fallback_kwargs,
                    )
                )
                logger.info("{} 已装配备用 LLM 端点：{}", label, group.fallback_model_name)
            elif group.fallback_partial:
                logger.warning(
                    "{} 备用端点配置不完整（需 BASE_URL / API_KEY / MODEL_NAME 三项齐全），已忽略",
                    label,
                )

        # ── 基础设施：进程内唯一，全部由本处构造并在 aclose() 释放 ──
        cfg = self.settings
        self.http = get_shared_client()
        self.redis = RedisClient(cfg.REDIS)
        self.minio = MinioTools(cfg.MINIO)
        self.gbase = GBasePool(cfg.GBASE, db_name=cfg.GBASE.db)
        self.nengkai = NengkaiClient(self.http, self.settings)
        self.governance = exec_callback
        self.intention_llm = llm_int
        self.answer_llm = llm_ans
        self.exec_llm = llm_exec

        # ── 业务服务：只接受显式注入 ──
        self.skip_connection = SkipConnectionService(
            client=self.http, history_log_url=cfg.HISTORY_LOG_URL
        )
        self.stuff_matched_qa = StuffMatchedQAService()
        self.attachment_data_extraction = AttachmentDataExtractService(
            minio=self.minio,
            http=self.http,
            doc2md_url=cfg.DOC2MD_URL,
            doc2md_timeout=cfg.DOC2MD_TIMEOUT,
        )
        self.preprocess_query = PreprocessQueryService(llm_int)
        self.rag = RAGService(
            client=self.http,
            query_base_url=cfg.RAG_SERVICE_URL,
            spec_query_base_url=cfg.QUERY_KNOWLEDGE_BY_IDS_URL,
        )
        # is_spec_answer 复用同一份 RAG 客户端与规则缓存
        self.rule_match = RuleMatchService(rag=self.rag)
        self.is_spec_answer = self.rule_match
        self.retrieved_add = RetrievedAddService(
            client=self.http,
            query_url=cfg.QUERY_KNOWLEDGE_BY_IDS_URL,
            keywords_url=cfg.KEYWORDS_URL,
            knowledge_ids_url=cfg.KNOWLEDGE_IDS_BY_KEYWORD_URL,
        )
        self.candidate_selection = CandidateSelectionService(llm_int)
        self.get_similar_qa = GetSimilarQAService()
        self.qa_matching = QAMatchingService(llm_int)
        self.info_query = InfoQueryService(
            llm_int,
            gbase=self.gbase,
            redis=self.redis,
            nengkai=self.nengkai,
            http=self.http,
            zc_base_url=cfg.ZC_USER_INFO_API_URL,
            staff_no=cfg.ZHICE_STAFF_NO,
            timeout=cfg.INFO_QUERY_TIMEOUT,
        )
        self.redirection = RedirectionService()
        self.answer_generation = AnswerGenerationService(
            llm_ans,
            client=self.http,
            api_code_extend_url=cfg.API_CODE_EXTEND_URL,
        )
        self.attachment_judge = AttachmentJudgeService()

        self.agent_gateway = AgentGateway(
            settings=self.settings,
            rag=self.rag,
            zc=self.info_query.zc_client,
            nk=self.info_query.nk_client,
        )
        self.exec_agent = ExecutorAgentRunner(llm_exec, self.agent_gateway, self.settings)

        # 启动期 LLM 预热失败的快照，由 /ready 的 startup.degraded 暴露；
        # GBase 不记入此处（有实时 probe + 惰性重连，见 startup()）。
        self.startup_degraded: list[str] = []

    async def startup(self) -> None:
        """启动期自检：GBase 建连与 LLM 预热均为**非阻断**。

        上游在启动瞬间抖动不应让进程起不来：失败只记日志并登记到
        ``startup_degraded``，由 ``/ready`` 暴露给编排系统决定流量接入；
        ``/health`` 仍只表示进程存活，容器不会被误重启。
        配置缺项仍由 ``Settings.validate()`` 在 lifespan 中阻断。

        GBase 走惰性连接：``connect()`` 幂等，启动期失败后请求与
        ``/ready`` 的 ``probe()`` 会重试建连，恢复后 ``/ready`` 自动回到 ready。
        """
        logger.info("正在初始化 GBase 连接池…")
        try:
            await self.gbase.connect()
            logger.info("GBase 连接池已建立（启动期）")
        except Exception as exc:  # noqa: BLE001 - 启动期上游不可达不阻断进程
            # 不登记到 startup_degraded：GBase 有实时 probe()，
            # 惰性重连成功后 /ready 会自动回到 ready，无需重启实例。
            logger.opt(exception=exc).warning(
                "GBase 启动期建连失败，已降级为惰性重连（/ready 的 checks.gbase 实时反映）"
            )

        if not self.settings.WARMUP_ON_STARTUP:
            return

        # 三个客户端的预热互不依赖，并发执行以缩短启动耗时；
        # 走公共 API，使预热同样受超时/重试/限流/缓存与调用日志覆盖。
        clients = (
            ("INT_LLM", self.intention_llm),
            ("ANS_LLM", self.answer_llm),
            ("EXEC_LLM", self.exec_llm),
        )
        results = await asyncio.gather(
            *(svc.invoke_text("连通性预热", "你好") for _, svc in clients),
            return_exceptions=True,
        )
        for (label, _), result in zip(clients, results):
            if isinstance(result, BaseException):
                self.startup_degraded.append(label)
                logger.opt(exception=result).warning(
                    "{} 预热失败，已降级（/ready 会报 degraded）| {}: {}",
                    label, type(result).__name__, result,
                )
            elif not result:
                self.startup_degraded.append(label)
                logger.warning("{} 预热返回空内容，已降级（/ready 会报 degraded）", label)
        if not self.startup_degraded:
            logger.info("LLM 客户端预热完成")

    async def aclose(self) -> None:
        """按创建的逆序释放资源，任一失败不影响其余清理。"""
        self.llm_cache.clear()
        from app.data_acquisition.party_interfaces.api_code_extend import (
            clear_cache as clear_api_code_cache,
        )
        from app.data_acquisition.vector_retrieval.keywords_client import (
            clear_cache as clear_keyword_cache,
        )

        clear_api_code_cache()
        clear_keyword_cache()
        for label, coro in (
            ("智策中枢客户端", self.info_query.close()),
            ("共享 HTTP 连接池", aclose_shared_client()),
            ("Redis 连接池", self.redis.close()),
            ("GBase 连接池", self.gbase.close()),
        ):
            try:
                await coro
                logger.info("{}已关闭", label)
            except Exception as exc:  # noqa: BLE001 - 清理阶段必须尽力而为
                logger.warning("关闭{}失败: {}", label, exc)
