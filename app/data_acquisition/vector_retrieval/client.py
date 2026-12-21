"""RAG 检索服务客户端：与独立向量检索服务通信，并把结果转成下游 QA 结构。"""
from __future__ import annotations

from typing import Any

import asyncio

import httpx
from loguru import logger

from app.core.defaults import RAG_SERVICE_URL as DEFAULT_RAG_URL
from app.infrastructure.http import TimeoutPolicies, create_async_client, get_shared_client

from .models import QueryByIdsRequest, SearchResponseData

# 独立调用 / RuleMatchService 缺省服务的占位值来自 app/core/defaults.py；
# 生产地址由 AppContext 注入。


class RAGService:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        query_base_url: str = DEFAULT_RAG_URL,
        spec_query_base_url: str = DEFAULT_RAG_URL,
        own_client: bool = False,
    ) -> None:
        self.query_base_url = query_base_url
        self.spec_query_base_url = spec_query_base_url
        if client is not None:
            self.client = client
            self._owns_client = False
        elif own_client:
            self.client = create_async_client()
            self._owns_client = True
        else:
            self.client = get_shared_client()
            self._owns_client = False

    async def query(
        self,
        question: str,
        abstract: str,
        region_num: str | None = None,
        include_999: bool = True,
        timeout: float = 300.0,
    ) -> list[dict[str, Any]]:
        """分别用清洗后的问题与摘要检索，去重后按相似度降序返回 QA 列表。"""
        if include_999:
            region_nums = ["999"] if not region_num or region_num == "999" else [region_num, "999"]
        else:
            region_nums = [region_num] if region_num else []

        merged: dict[str, Any] = {}

        async def search(query_text: str, top_k: int, score_threshold: float) -> None:
            if not query_text.strip():
                return
            payload = {
                "query": query_text,
                "top_k": top_k,
                "score_threshold": score_threshold,
                "region_nums": region_nums,
            }
            try:
                response = await self.client.post(
                    self.query_base_url,
                    json=payload,
                    timeout=TimeoutPolicies.RAG.timeout(total=timeout),
                )
                response.raise_for_status()
                search_response = SearchResponseData(**response.json())
                for item in search_response.results:
                    previous = merged.get(item.id)
                    if previous is None or item.similarity_score > previous.similarity_score:
                        merged[item.id] = item
            except httpx.HTTPStatusError as exc:
                logger.error(
                    "RAG 检索 HTTP 异常 query={} status={} body={}",
                    query_text, exc.response.status_code, exc.response.text,
                )
            except Exception:
                logger.exception("RAG 检索失败 query={}", query_text)

        # 两路检索互不依赖，并发执行以缩短主链路延迟
        await asyncio.gather(
            search(question, top_k=7, score_threshold=0.3),
            search(abstract, top_k=3, score_threshold=0.3),
        )

        unique = sorted(merged.values(), key=lambda item: item.similarity_score, reverse=True)
        qa_list: list[dict[str, Any]] = []
        for index, item in enumerate(unique, start=1):
            metadata = dict(item.metadata or {})
            metadata.pop("content", None)
            qa_list.append({
                "index": index,
                "access_key": item.id,
                "question": item.text,
                "answer": item.content,
                "metadata": metadata,
            })
        return qa_list

    async def spec_query(
        self,
        ids: list[str],
        collection_name: str | None = None,
        region_num: str | None = None,
        timeout: float = 60.0,
    ) -> list[dict[str, Any]]:
        """按 ID 批量取回知识条目。"""
        if not ids:
            return []

        request = QueryByIdsRequest(
            ids=ids,
            collection_name=collection_name,
            region_num=region_num,
        )
        try:
            response = await self.client.post(
                self.spec_query_base_url,
                json=request.model_dump(),
                timeout=TimeoutPolicies.RAG_BY_IDS.timeout(total=timeout),
            )
            response.raise_for_status()
            raw_items = response.json().get("data", [])
        except httpx.HTTPStatusError as exc:
            logger.error(
                "RAG 按 ID 查询 HTTP 异常 ids={} status={} body={}",
                ids, exc.response.status_code, exc.response.text,
            )
            return []
        except Exception:
            logger.exception("RAG 按 ID 查询失败 ids={}", ids)
            return []

        qa_list: list[dict[str, Any]] = []
        for index, item in enumerate(raw_items, start=1):
            metadata = dict(item.get("metadata") or {})
            answer = metadata.pop("content", "")
            qa_list.append({
                "index": index,
                "access_key": str(item.get("id")),
                "question": item.get("text", ""),
                "answer": answer,
                "metadata": metadata,
            })
        return qa_list

    async def close(self) -> None:
        # 共享连接池由 AppContext 统一关闭，单个服务不得越权关掉全局池
        if self._owns_client:
            await self.client.aclose()
