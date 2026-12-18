from __future__ import annotations

import asyncio
import time
from typing import Dict, List

from loguru import logger

from app.data_acquisition.vector_retrieval.client import RAGService
from app.domain.rule_conditions import check_match, clean_and_transform_text, parse_condition

# 「停止匹配」规则来自固定知识 ID，低频变动；缓存后不再每请求做一次串行 HTTP
SPEC_IDS = ("202607071721250166",)
SPEC_CACHE_TTL_SECONDS = 300.0


class RuleMatchService:
    def __init__(
        self,
        rag: RAGService | None = None,
        *,
        spec_cache_ttl: float = SPEC_CACHE_TTL_SECONDS,
    ) -> None:
        self._rag = rag
        self._spec_cache_ttl = max(0.0, float(spec_cache_ttl))
        self._spec_cache: tuple[float, str] | None = None
        self._spec_lock = asyncio.Lock()

    async def _stop_question(self) -> str:
        """取回并缓存固定知识 ID 对应的停止匹配规则文本。"""
        cached = self._spec_cache
        if cached and cached[0] > time.monotonic():
            return cached[1]

        async with self._spec_lock:
            cached = self._spec_cache
            if cached and cached[0] > time.monotonic():
                return cached[1]
            rag = self._rag or RAGService()
            try:
                qa_list = await rag.spec_query(ids=list(SPEC_IDS))
                question = str(qa_list[0].get("question", "")) if qa_list else ""
                logger.info("spec_query result for ids {}: {}", list(SPEC_IDS), qa_list)
            finally:
                if self._rag is None:
                    await rag.close()
            self._spec_cache = (time.monotonic() + self._spec_cache_ttl, question)
            return question

    async def rule_match_with_reasons(
            self, retrieved_qa: List[Dict], user_query: str
    ) -> tuple[List[dict], List[str]]:
        """
        主匹配逻辑，并额外返回规则过滤阶段所有「被排除候选」的原因。

        重构后过程日志统一由调用方（workflow/handlers.py）写入 custom stream，
        这里只负责收集原因；每条原因写明排除类别与候选 q，文案按命中语义明确化。
        条件规则的解析与匹配复用 app/domain/rule_conditions.py，与 agent 侧同口径。
        """
        rule_filtered_qa_1 = []
        rule_filtered_qa_2 = []
        # 规则过滤阶段各类「排除候选」的原因，供调用方输出过程日志
        rule_excluded_reasons: List[str] = []
        ############### 第一步，排除无意义的qa，一般情况下，就是q为“。。。”的qa ###############
        for item in retrieved_qa:
            matched_question = item.get("question", "")
            if clean_and_transform_text(matched_question):
                rule_filtered_qa_1.append(item)
            else:
                rule_excluded_reasons.append(
                    f"因问题清洗后为空（无意义）排除的候选q: {matched_question}"
                )

        ############### 第二步，通过 metadata 中 设置的匹配规则 进行过滤 ###############
        for item in rule_filtered_qa_1:
            if item['access_key'] in SPEC_IDS:
                rule_excluded_reasons.append(
                    f"因固定知识ID跳过规则排除的候选q: {item.get('question', '')}"
                )
                continue

            # 根据元数据中记录的规则过滤
            metadata = item.get("metadata", {})
            pass_condition_str = metadata.get("关键匹配", "")
            stop_condition_str = metadata.get("停止匹配", "")

            # 1. 如果未设置匹配规则，直接添加入候选
            if not pass_condition_str and not stop_condition_str:
                rule_filtered_qa_2.append(item)
                continue

            # 检查是否匹配
            is_pass = check_match(user_query, parse_condition(pass_condition_str))
            is_stop = check_match(user_query, parse_condition(stop_condition_str))

            # 2. 如果满足停止匹配规则，直接抛弃 (停止匹配为空时，is_stop=False，会进行下面关键匹配校验)
            if is_stop:
                rule_excluded_reasons.append(
                    f"因命中停止匹配规则排除的候选q: {item.get('question', '')}"
                )
                continue

            # 3. 如果关键匹配为空，添加入候选
            if not pass_condition_str:
                rule_filtered_qa_2.append(item)

            # 4. 如果关键匹配不为空，且通过验证时，添加入候选，否则不加入候选
            # 意味着，如果设置了"关键匹配"，问题中必须出现"关键匹配"覆盖的关键词
            if pass_condition_str and is_pass:
                rule_filtered_qa_2.append(item)
            elif pass_condition_str:
                rule_excluded_reasons.append(
                    f"因未命中关键匹配规则排除的候选q: {item.get('question', '')}"
                )

        return rule_filtered_qa_2, rule_excluded_reasons

    async def rule_match(self, retrieved_qa: List[Dict], user_query: str) -> List[dict]:
        """主匹配逻辑；保持原有返回类型，兼容既有调用方。"""
        filtered, _ = await self.rule_match_with_reasons(retrieved_qa, user_query)
        return filtered

    async def is_spec_answer(self, user_query: str) -> bool:
        """判断是否命中固定知识 ID 的停止匹配规则（规则带 TTL 缓存）。"""
        try:
            stop_question = await self._stop_question()
            if stop_question:
                is_stop = check_match(user_query, parse_condition(stop_question))
                logger.info(
                    "User query '{}' matched stop rule '{}': {}",
                    user_query, stop_question, is_stop,
                )
                return is_stop
        except Exception as exc:  # noqa: BLE001 - 规则查询失败按「非特殊答案」降级
            logger.exception("Error in is_spec_answer: {}", exc)
        return False
