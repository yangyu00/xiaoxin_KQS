"""检索结果补充：命中关键词后按 ID 从 Milvus 中间件补回 QA 条目。"""
from typing import List, Dict, Any

import httpx
from app.core.settings import settings

from .keywords_client import get_ids, get_keywords
from .models import QueryByIdsRequest


class RetrievedAddService:
    KEYWORDS_URL = settings.KEYWORDS_URL
    QUERY_KNOWLEDGE_BY_IDS_URL = settings.QUERY_KNOWLEDGE_BY_IDS_URL

    async def add_retrieved_with_reasons(
            self,
            user_query: str,
            retrieved_qa: List[Dict[str, Any]]
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        """
        关键词 / 知识 ID 补回，并返回整条召回链路的过程原因。

        原因由调用方（workflow/handlers.py）统一写入 custom stream；
        服务层不直接依赖 stream。返回 (候选列表, 原因列表)。
        """
        reasons: List[str] = []

        all_keywords = await get_keywords(reasons=reasons)
        if not all_keywords:
            if not reasons:
                reasons.append("关键词召回：关键词表为空，未补充候选")
            return retrieved_qa, reasons

        keywords_list = []
        for k in all_keywords:
            if k in user_query:
                keywords_list.append(k)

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

        ids: List[str] = []
        for k in keywords_list:
            k_ids = await get_ids(k, reasons=reasons)
            if not isinstance(k_ids, list):
                reasons.append(
                    f"关键词召回：关键词「{k}」查知识ID返回非列表，已忽略"
                )
                continue
            ids.extend(k_ids)
            reasons.append(f"关键词召回：关键词「{k}」查到 {len(k_ids)} 个知识ID")

        if not ids:
            reasons.append("关键词召回：命中关键词均未查到知识ID，未补充候选")
            return retrieved_qa, reasons

        request_payload = QueryByIdsRequest(ids=ids)
        access_key_set = set()
        for item in retrieved_qa:
            access_key_set.add(item['access_key'])

        added = 0
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    self.QUERY_KNOWLEDGE_BY_IDS_URL,
                    json=request_payload.model_dump(),
                    timeout=10.0,
                )

                response.raise_for_status()
                raw_data = response.json()

                results_data = raw_data.get("data", [])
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
                    added += 1
                    # 与「因access_key重复排除补回候选q」对称：成功补回也必须留痕，
                    # 否则日志只有「补回 N 条候选」汇总，无法定位补回的是哪一条。
                    # 交调用方（workflow/handlers.py）逐条写成 logs 事件。
                    reasons.append(
                        f"补回候选 access_key={access_key}, index={base_idx_len + 1}, "
                        f"q: {item_data.get('text', '')}"
                    )

            if added:
                reasons.append(
                    f"关键词召回：按 {len(ids)} 个知识ID查询，补回 {added} 条候选"
                )

        except Exception as e:
            # 原实现此处为裸 except 静默吞异常；保留降级行为，但把原因交出去。
            reasons.append(
                f"关键词召回：按知识ID查询失败（{type(e).__name__}: {e}），未补充候选"
            )

        return retrieved_qa, reasons

    async def add_retrieved(
            self,
            user_query: str,
            retrieved_qa: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """关键词 / 知识 ID 补回；保持原有签名与返回类型，兼容既有调用方。"""
        qa_list, _ = await self.add_retrieved_with_reasons(user_query, retrieved_qa)
        return qa_list
