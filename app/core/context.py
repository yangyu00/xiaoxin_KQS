"""应用依赖容器。

所有服务在 ``AppContext.__post_init__`` 一处装配，由 lifespan 统一创建与关闭，
工作节点通过参数注入依赖。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx
from loguru import logger

from app.core.settings import Settings, settings
from app.data_acquisition.party_interfaces.gbase import GBasePool
from app.data_acquisition.party_interfaces.info_query import InfoQueryService
from app.data_acquisition.vector_retrieval.client import RAGService
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService
from app.infrastructure.http import create_async_client
from app.infrastructure.redis_client import RedisClient, redis_client
from app.services.answer_generation import AnswerGenerationService
from app.services.attachment_data_extraction import AttachmentDataExtractService
from app.services.attachment_judge import AttachmentJudgeService
from app.services.base_llm import BaseLLMService
from app.services.candidate_selection import CandidateSelectionService
from app.services.get_similar_qa import GetSimilarQAService
from app.services.multi_api import MultiAPIService
from app.services.preprocess_query import PreprocessQueryService
from app.services.qa_matching import QAMatchingService
from app.services.redirection import RedirectionService
from app.services.rule_match import RuleMatchService
from app.services.skip_connection import SkipConnectionService
from app.services.stuff_matched_qa import StuffMatchedQAService


def _llm(group) -> BaseLLMService:
    return BaseLLMService(
        base_url=group.base_url,
        model=group.model_name,
        api_key=group.api_key,
        temperature=group.temperature,
    )


@dataclass
class AppContext:
    """一次应用生命周期内共享的全部依赖。"""

    settings: Settings = field(default_factory=lambda: settings)

    intention_llm: BaseLLMService = field(init=False)
    answer_llm: BaseLLMService = field(init=False)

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
    multi_api: MultiAPIService = field(init=False)

    redis: RedisClient = field(init=False)
    gbase: GBasePool = field(init=False)
    http: httpx.AsyncClient = field(init=False)

    def __post_init__(self) -> None:
        llm_int = _llm(self.settings.INT_LLM)
        llm_ans = _llm(self.settings.ANS_LLM)
        self.http = create_async_client()
        self.gbase = GBasePool(self.settings.GBASE, db_name=self.settings.GBASE.db)
        self.intention_llm = llm_int
        self.answer_llm = llm_ans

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
        self.multi_api = MultiAPIService()

        self.redis = redis_client

    async def startup(self) -> None:
        """建立连接并按配置做一次 LLM 预热。"""
        logger.info("正在初始化 GBase 连接池…")
        await self.gbase.connect()
        if self.settings.WARMUP_ON_STARTUP:
            # 两个客户端的预热互不依赖，并发执行以缩短启动耗时
            int_cfg, ans_cfg = self.settings.INT_LLM, self.settings.ANS_LLM
            try:
                await asyncio.gather(
                    self.intention_llm.llm.ainvoke([("human", "你好")]),
                    self.answer_llm.llm.ainvoke([("human", "你好")]),
                )
            except Exception as exc:
                logger.opt(exception=exc).error(
                    "LLM 客户端预热失败 | 输入=你好 | "
                    "INT_LLM 模型={} 端点={} | ANS_LLM 模型={} 端点={} | {}: {}".format(
                        int_cfg.model_name, int_cfg.base_url,
                        ans_cfg.model_name, ans_cfg.base_url,
                        type(exc).__name__, exc,
                    )
                )
                raise
            logger.info("LLM 客户端预热完成")

    async def aclose(self) -> None:
        """按创建的逆序释放资源，任一失败不影响其余清理。"""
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
