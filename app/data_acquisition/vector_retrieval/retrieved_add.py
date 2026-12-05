"""检索结果补充：命中关键词后按 ID 从 Milvus 中间件补回 QA 条目。

原位于 ``app/services/retrieved_add.py``，实现已迁至本模块；旧路径保留兼容转发。"""
from typing import List, Dict, Any

import httpx
from app.core.settings import settings

from .keywords_client import get_ids, get_keywords
from .models import QueryByIdsRequest


class RetrievedAddService:
    KEYWORDS_URL = settings.KEYWORDS_URL
    QUERY_KNOWLEDGE_BY_IDS_URL = settings.QUERY_KNOWLEDGE_BY_IDS_URL

    async def add_retrieved(
            self,
            user_query: str,
            retrieved_qa: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        # 1. 异步调用接口获取keywords
        all_keywords = await get_keywords()
        if not all_keywords:
            return retrieved_qa

        # 2. 提取包含在问题中的keyword
        keywords_list = []
        for k in all_keywords:
            if k in user_query:
                keywords_list.append(k)

        # 3. 异步调用接口获取access_keys
        ids = []
        for k in keywords_list:
            ids.extend(await get_ids(k))

        if not ids:
            return retrieved_qa

        # 4. 将匹配的 access_keys 注入 retrieved_qa
        request_payload = QueryByIdsRequest(ids=ids)
        access_key_set = set()
        for item in retrieved_qa:
            access_key_set.add(item['access_key'])

        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(self.QUERY_KNOWLEDGE_BY_IDS_URL, json=request_payload.model_dump(),
                                             timeout=10.0)

                response.raise_for_status()
                raw_data = response.json()

                # 4. 解析响应数据
                results_data = raw_data.get("data", [])

                for idx, item_data in enumerate(results_data):
                    access_key = str(item_data.get("id"))
                    if access_key in access_key_set:
                        continue
                    else:
                        access_key_set.add(access_key)

                    # item_data 是从 Milvus 查询出的原始字典
                    metadata = item_data.get("metadata", {}) or {}

                    # 从 metadata 中提取 'content' 作为 answer，并将其从 metadata 中移除以避免冗余
                    answer = metadata.pop("content", "")

                    base_idx_len = len(retrieved_qa)
                    retrieved_qa.append({
                        "index": base_idx_len + 1,
                        "access_key": access_key,
                        "question": item_data.get("text", ""),
                        "answer": answer,
                        "metadata": metadata
                    })

            return retrieved_qa

        except:
            return retrieved_qa
