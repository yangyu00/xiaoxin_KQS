"""应用装配根（依赖容器）。

放在 ``app`` 顶层而非 ``core``：装配根需要认识并组装各层，``core`` 只应提供
被各层复用的底层能力，不应反向依赖 agents / services / data_acquisition。
所有服务在 ``AppContext.__post_init__`` 一处装配，由 lifespan 统一创建与关闭，
工作节点通过参数注入依赖。"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, replace

import httpx
from loguru import logger

from app.agents.gateway import AgentGateway
from app.agents.runner import ExecutorAgentRunner
from app.core.settings import Settings
from app.data_acquisition.party_interfaces.gbase import GBasePool
from app.data_acquisition.party_interfaces.nengkai.client import NengkaiClient
from app.data_acquisition.vector_retrieval.client import RAGService
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService
from app.infrastructure.http import aclose_shared_client, get_shared_client
from app.infrastructure.llm import (
    CallPolicy,
    CircuitBreaker,
    LLMCallConfig,
    LLMRateLimiter,
    LLMService,
    ResponseCache,
)
from app.infrastructure.llm.governance import CallGovernor
from app.infrastructure.minio_client import MinioTools
from app.infrastructure.redis_client import RedisClient
from app.services.answer_generation import AnswerGenerationService
from app.services.attachment_data_extraction import AttachmentDataExtractService
from app.services.attachment_judge import AttachmentJudgeService
from app.services.candidate_selection import CandidateSelectionService
from app.services.get_similar_qa import GetSimilarQAService
from app.services.info_query import InfoQueryService
from app.services.preprocess_query import PreprocessQueryService
from app.services.qa_matching import QAMatchingService
from app.services.redirection import RedirectionService
from app.services.rule_match import RuleMatchService
from app.services.skip_connection import SkipConnectionService
from app.services.stuff_matched_qa import StuffMatchedQAService


def _llm(
    group,
    call_cfg: LLMCallConfig,
    *,
    limiter: LLMRateLimiter,
    cache: ResponseCache,
    breaker=None,
    governor: CallGovernor | None = None,
) -> LLMService:
    return LLMService(
        base_url=group.base_url,
        model=group.model_name,
        api_key=group.api_key,
        temperature=group.temperature,
        config=call_cfg,
        limiter=limiter,
        cache=cache,
        breaker=breaker,
        governor=governor,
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
    governance: CallGovernor = field(init=False)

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
        int_group = self.settings.INT_LLM
        ans_group = self.settings.ANS_LLM
        # Agent 链路的传输层重试次数由 AGENT_LLM_MAX_RETRIES 单独指定；
        # 开启后由同一份 CallPolicy 执行，不并入治理状态机的 cfg。
        agent_cfg = replace(call_cfg, max_retries=call_cfg.agent_max_retries)
        agent_policy = CallPolicy(agent_cfg)

        def _breaker() -> CircuitBreaker:
            return CircuitBreaker(
                failure_threshold=call_cfg.cb_failure_threshold,
                recovery_timeout=call_cfg.cb_recovery_timeout,
                half_open_max=call_cfg.cb_half_open_max,
            )

        # 每个模型端点一个治理状态机，全部由 AppContext 构造并显式注入。
        # ANS 主端点的 invoke_*（普通生成）、invoke_stream 与 awrap_model_call
        # （Agent）共用 answer_governor：_tickets、连续脏输出计数与日志口径不再
        # 按链路分裂，/ready 看到的就是该端点的真实在途状态。
        # 备用端点各有独立 breaker / governor，但共享 limiter / cache，避免
        # 切备用等于额度翻倍，也避免备用成功误闭合主端点熔断。
        int_breaker = _breaker()
        int_governor = CallGovernor(
            limiter=self.llm_limiter, breaker=int_breaker, cfg=call_cfg,
            label="INT_LLM", model=int_group.model_name,
            endpoint=int_group.base_url, cache=self.llm_cache,
        )
        answer_breaker = _breaker()
        answer_governor = CallGovernor(
            limiter=self.llm_limiter, breaker=answer_breaker, cfg=call_cfg,
            label="ANS_LLM", model=ans_group.model_name,
            endpoint=ans_group.base_url, cache=self.llm_cache,
        )
        ans_fallback_breaker = _breaker()
        ans_fallback_governor = CallGovernor(
            limiter=self.llm_limiter, breaker=ans_fallback_breaker, cfg=call_cfg,
            label="ANS_LLM_FALLBACK", model=ans_group.fallback_model_name,
            endpoint=ans_group.fallback_base_url, cache=self.llm_cache,
        )
        # /ready 的统一观测入口：键为端点标签，值为该端点唯一的状态机。
        self.governors: dict[str, CallGovernor] = {
            "INT_LLM": int_governor,
            "ANS_LLM": answer_governor,
        }

        llm_int = _llm(
            int_group, call_cfg,
            limiter=self.llm_limiter, cache=self.llm_cache,
            breaker=int_breaker, governor=int_governor,
        )
        # ANS_LLM 同时服务「普通答案生成」与「多接口 Executor Agent」两条链路：
        # 同一个模型端点 + 同一份 LLM_CALL 策略 + 同一份额度 / 缓存 / 熔断 /
        # 治理状态机，但处理逻辑不合并——前者走 invoke_stream，后者走 create_agent。
        llm_ans = _llm(
            ans_group, call_cfg,
            limiter=self.llm_limiter, cache=self.llm_cache,
            breaker=answer_breaker, governor=answer_governor,
        )
        llm_exec = _llm(
            ans_group, call_cfg,
            limiter=self.llm_limiter, cache=self.llm_cache,
            breaker=answer_breaker, governor=answer_governor,
        )

        if int_group.has_fallback:
            int_fallback_breaker = _breaker()
            int_fallback_governor = CallGovernor(
                limiter=self.llm_limiter, breaker=int_fallback_breaker, cfg=call_cfg,
                label="INT_LLM_FALLBACK", model=int_group.fallback_model_name,
                endpoint=int_group.fallback_base_url, cache=self.llm_cache,
            )
            self.governors["INT_LLM_FALLBACK"] = int_fallback_governor
            llm_int.set_fallback(
                _llm(int_group.fallback_group(), call_cfg,
                     limiter=self.llm_limiter, cache=self.llm_cache,
                     breaker=int_fallback_breaker, governor=int_fallback_governor)
            )
            logger.info("INT_LLM 已装配备用 LLM 端点：{}", int_group.fallback_model_name)
        elif int_group.fallback_partial:
            logger.warning(
                "INT_LLM 备用端点配置不完整（需 BASE_URL / API_KEY / MODEL_NAME 三项齐全），已忽略"
            )

        if ans_group.has_fallback:
            self.governors["ANS_LLM_FALLBACK"] = ans_fallback_governor
            llm_ans.set_fallback(
                _llm(ans_group.fallback_group(), call_cfg,
                     limiter=self.llm_limiter, cache=self.llm_cache,
                     breaker=ans_fallback_breaker, governor=ans_fallback_governor)
            )
            # agent 的备用模型由 GovernanceMiddleware 经 ModelRequest.override
            # 在单次调用内切换。
            llm_exec.set_fallback(
                _llm(ans_group.fallback_group(), call_cfg,
                     limiter=self.llm_limiter, cache=self.llm_cache,
                     breaker=ans_fallback_breaker, governor=ans_fallback_governor)
            )
            logger.info("ANS_LLM 已装配备用 LLM 端点：{}", ans_group.fallback_model_name)
        elif ans_group.fallback_partial:
            logger.warning(
                "ANS_LLM 备用端点配置不完整（需 BASE_URL / API_KEY / MODEL_NAME 三项齐全），已忽略"
            )

        # ── 基础设施：进程内唯一，全部由本处构造并在 aclose() 释放 ──
        cfg = self.settings
        self.http = get_shared_client()
        self.redis = RedisClient(cfg.REDIS)
        self.minio = MinioTools(cfg.MINIO)
        self.gbase = GBasePool(cfg.GBASE, db_name=cfg.GBASE.db)
        self.nengkai = NengkaiClient(self.http, self.settings)
        self.governance = answer_governor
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
        # 治理中间件与 LLMService 共用同一个 CallGovernor 与同一份 CallPolicy；
        # 主备选择、首事件前失败补切都在 awrap_model_call 内完成，节点层不参与。
        self.exec_agent = ExecutorAgentRunner(
            llm_exec, self.agent_gateway, self.settings,
            governor=answer_governor,
            fallback_governor=ans_fallback_governor,
            policy=agent_policy,
        )

        # 启动期 LLM 预热失败的快照：label -> 记录时的 monotonic 时间戳。
        # /ready 在 TTL 到期后按标签重探一次，恢复即自动清除（见 routes._refresh_startup_degraded）；
        # GBase 不记入此处（有实时 probe + 惰性重连，见 startup()）。
        self.startup_degraded: dict[str, float] = {}

    async def settle_stale_governors(self, *, ttl: float | None = None) -> int:
        """显式回收所有端点治理状态机里的超期未成对票据，返回回收条数。

        生产链路刻意不做 TTL 自动结算：超过 ENTRY_TTL_SECONDS 的长流式调用仍
        可能正常收尾，自动按失败结算会误记熔断失败、且真实 usage 无法结算。
        因此这里只作为运维入口——/ready 暴露各端点的 stale 数，确认异常后
        再显式调用本方法（或由运维脚本触发），不在每次健康检查里自动执行。
        """
        total = 0
        for governor in getattr(self, "governors", {}).values():
            for key in governor.stale_keys(ttl=ttl):
                ticket = governor._tickets.get(key)
                if ticket is not None and await governor.settle_stale(ticket, key=key):
                    total += 1
        return total

    async def startup(self) -> None:
        """启动期自检：GBase 建连与 LLM 预热均为**非阻断**。

        上游在启动瞬间抖动不应让进程起不来：失败只记日志并登记到
        ``startup_degraded``（带时间戳，TTL 到期后可由 /ready 重探自愈）；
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

        # 两组端点（INT / ANS）的预热互不依赖，并发执行以缩短启动耗时；
        # ANS 同时覆盖普通生成与 Agent 链路，无需第三次预热。
        # 走公共 API，使预热同样受超时/重试/限流/缓存与调用日志覆盖。
        clients = (
            ("INT_LLM", self.intention_llm),
            ("ANS_LLM", self.answer_llm),
        )
        results = await asyncio.gather(
            *(svc.invoke_text("连通性预热", "你好") for _, svc in clients),
            return_exceptions=True,
        )
        for (label, _), result in zip(clients, results, strict=False):
            if isinstance(result, BaseException):
                self.startup_degraded[label] = time.monotonic()
                logger.opt(exception=result).warning(
                    "{} 预热失败，已降级（/ready 会报 degraded）| {}: {}",
                    label, type(result).__name__, result,
                )
            elif not result:
                self.startup_degraded[label] = time.monotonic()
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
