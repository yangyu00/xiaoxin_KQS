"""检索结果补充：命中关键词后按 ID 从 Milvus 中间件补回 QA 条目。"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.infrastructure.http import TimeoutPolicies

from .keywords_client import get_ids, get_keywords
from .models import QueryByIdsRequest

# 仅用于独立调用 / 契约测试的本地占位值；生产地址由 AppContext 注入。
DEFAULT_QUERY_BY_IDS_URL = "http://localhost:8001"

MAX_CONCURRENT_KEYWORD_LOOKUPS = 8


class RetrievedAddService:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        query_url: str = DEFAULT_QUERY_BY_IDS_URL,
        keywords_url: str | None = None,
        knowledge_ids_url: str | None = None,
    ) -> None:
        # 全部由 AppContext 注入共享连接池与显式地址；不读取全局 settings 单例。
        # keywords_url / knowledge_ids_url 为 None 时沿用客户端的本地占位值，
        # 以便契约测试的替身函数保持原有调用签名。
        self._client = client
        self.QUERY_KNOWLEDGE_BY_IDS_URL = query_url
        self._keywords_url = keywords_url
        self._knowledge_ids_url = knowledge_ids_url

    async def _query_by_ids(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        kwargs = {
            "json": payload,
            "timeout": TimeoutPolicies.KEYWORDS.timeout(),
        }
        if self._client is not None:
            response = await self._client.post(
                self.QUERY_KNOWLEDGE_BY_IDS_URL, **kwargs
            )
            response.raise_for_status()
            return response.json().get("data", [])
        # 未注入时保留原有上下文管理写法（同时兼容以 AsyncClient 替身的契约测试）
        async with httpx.AsyncClient() as client:
            response = await client.post(self.QUERY_KNOWLEDGE_BY_IDS_URL, **kwargs)
            response.raise_for_status()
            return response.json().get("data", [])

    async def add_retrieved_with_reasons(
        self,
        user_query: str,
        retrieved_qa: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """关键词 / 知识 ID 补回，并返回整条召回链路的过程原因。"""
        reasons: list[str] = []
        # 只在确实注入时传参，保持未注入时（契约测试替身）的原有调用签名
        inject = {"client": self._client} if self._client is not None else {}
        keyword_inject = (
            {**inject, "url": self._keywords_url}
            if self._keywords_url is not None else inject
        )
        ids_inject = (
            {**inject, "url": self._knowledge_ids_url}
            if self._knowledge_ids_url is not None else inject
        )

        all_keywords = await get_keywords(reasons=reasons, **keyword_inject)
        if not all_keywords:
            if not reasons:
                reasons.append("关键词召回：关键词表为空，未补充候选")
            return retrieved_qa, reasons

        keywords_list = [k for k in all_keywords if k in user_query]
        if not keywords_list:
            reasons.append(
                f"关键词召回：原始问题未命中关键词表中的任一关键词"
                f"（共 {len(all_keywords)} 个），未补充候选"
            )
            return retrieved_qa, reasons

        reasons.append(f"关键词召回：命中关键词 {keywords_list}")
        missed = len(all_keywords) - len(keywords_list)
        if missed:
            reasons.append(
                f"关键词召回：关键词表中另有 {missed} 个关键词未命中，未参与召回"
            )

        # 各关键词的知识 ID 查询互不依赖：并发执行（限流），结果按顺序汇总，
        # 保证补回顺序与原串行实现一致。
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_KEYWORD_LOOKUPS)

        async def _lookup(keyword: str):
            async with semaphore:
                return await get_ids(keyword, reasons=reasons, **ids_inject)

        looked_up = await asyncio.gather(
            *(_lookup(k) for k in keywords_list), return_exceptions=True
        )

        ids: list[str] = []
        for keyword, k_ids in zip(keywords_list, looked_up):
            if isinstance(k_ids, BaseException):
                reasons.append(
                    f"关键词召回：关键词「{keyword}」查知识ID异常"
                    f"（{type(k_ids).__name__}: {k_ids}），未补充候选"
                )
                continue
            if not isinstance(k_ids, list):
                reasons.append(f"关键词召回：关键词「{keyword}」查知识ID返回非列表，已忽略")
                continue
            ids.extend(k_ids)
            reasons.append(f"关键词召回：关键词「{keyword}」查到 {len(k_ids)} 个知识ID")

        if not ids:
            reasons.append("关键词召回：命中关键词均未查到知识ID，未补充候选")
            return retrieved_qa, reasons

        request_payload = QueryByIdsRequest(ids=ids)
        access_key_set = {item["access_key"] for item in retrieved_qa}

        added = 0
        try:
            results_data = await self._query_by_ids(request_payload.model_dump())
            if not results_data:
                reasons.append(
                    f"关键词召回：按 {len(ids)} 个知识ID查询返回空结果，未补充候选"
                )

            for item_data in results_data:
                access_key = str(item_data.get("id"))
                if access_key in access_key_set:
                    reasons.append(
                        f"因access_key重复排除补回候选q: {item_data.get('text', '')}"
                    )
                    continue
                access_key_set.add(access_key)

                metadata = dict(item_data.get("metadata", {}) or {})
                answer = metadata.pop("content", "")

                base_idx_len = len(retrieved_qa)
                retrieved_qa.append({
                    "index": base_idx_len + 1,
                    "access_key": access_key,
                    "question": item_data.get("text", ""),
                    "answer": answer,
                    "metadata": metadata,
                })
                added += 1
                reasons.append(
                    f"补回候选 access_key={access_key}, index={base_idx_len + 1}, "
                    f"q: {item_data.get('text', '')}"
                )

            if added:
                reasons.append(f"关键词召回：按 {len(ids)} 个知识ID查询，补回 {added} 条候选")
        except Exception as exc:  # noqa: BLE001 - 召回补回是可选增强，失败只降级
            reasons.append(
                f"关键词召回：按知识ID查询失败（{type(exc).__name__}: {exc}），未补充候选"
            )

        return retrieved_qa, reasons

    async def add_retrieved(
        self,
        user_query: str,
        retrieved_qa: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """关键词 / 知识 ID 补回；保持原有签名与返回类型，兼容既有调用方。"""
        qa_list, _ = await self.add_retrieved_with_reasons(user_query, retrieved_qa)
        return qa_list
