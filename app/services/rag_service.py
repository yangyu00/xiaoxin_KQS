"""
RAG (Retrieval-Augmented Generation) 服务客户端。
负责与独立的 RAG 向量搜索服务进行通信，并将结果转换为 QA 格式。
"""

from typing import List, Dict, Any
import httpx
from app.core.config import config
from pydantic import BaseModel, Field
from typing import Optional
from loguru import logger


class SearchResultItem(BaseModel):
    """搜索结果项"""
    id: str = Field(..., description="向量ID")
    file_id: str = Field(..., description="文件ID")
    file_path: str = Field(..., description="文件路径")
    text: str = Field(..., description="问题")
    content: str = Field(..., description="答案")
    metadata: Optional[Dict[str, Any]] = Field(None, description="元数据")
    similarity_score: float = Field(..., description="相似度分数")
    distance: float = Field(..., description="距离")
    source: str = Field(..., description="所属集合和分区")


class SearchResponseData(BaseModel):
    """搜索响应数据结构"""
    query: str
    results: List[SearchResultItem]
    total: int
    search_time_ms: float


class QueryByIdsRequest(BaseModel):
    """查询指定 ID 列表的请求模型"""
    ids: List[str] = Field(..., description="要查询的向量 ID 列表")
    collection_name: Optional[str] = Field(None, description="集合名称")
    region_num: Optional[str] = Field(None, description="区域编号")


class RAGService:
    def __init__(self):
        self.query_base_url = config.RAG_SERVICE_URL
        self.spec_query_base_url = config.QUERY_KNOWLEDGE_BY_IDS_URL
        self.client = httpx.AsyncClient(timeout=100.0)

    async def query(
            self,
            question: str,
            abstract: str,
            region_num: Optional[str] = None,
            include_999: bool = True,
            timeout: float = 300.0
    ) -> List[Dict[str, Any]]:
        """
        向 RAG 服务的 semantic_search 接口发送查询请求，
        并将返回的 SearchResultItem 转换为 {index, question, answer, metadata} 格式的 QA 列表。

        Args:
            question: 清理后的问题文本。
            abstract: 摘要文本，用于辅助检索。
            region_num: 区域编码列表（可选）。
            include_999: 是否包含 999 区域。
            timeout: 请求超时时间。

        Returns:
            List of QA dicts compatible with downstream nodes:
            [
                {
                    "index": "...",
                    "question": "...",
                    "answer": "...",
                    "metadata": {...}
                },
                ...
            ]
        """
        # 1. 确保包含 "999"
        if include_999:
            if region_num == "999" or region_num is None or region_num == "":
                final_region_nums = ["999"]
            else:
                final_region_nums = [region_num, "999"]
        else:
            final_region_nums = [region_num] if region_num else []

        all_results_dict = {}  # 用于去重的字典 {s_item.id: SearchResultItem}

        # 2. 定义一个内部函数来执行搜索并合并结果
        async def perform_search(query_text: str, top_k: int = 10, score_threshold: float = 0.5):
            if not query_text.strip():
                return
            try:
                payload = {
                    "query": query_text,
                    "top_k": top_k,
                    "score_threshold": score_threshold,
                    "region_nums": final_region_nums
                }
                response = await self.client.post(self.query_base_url, json=payload, timeout=timeout)
                response.raise_for_status()

                raw_data = response.json()
                search_response = SearchResponseData(**raw_data)

                # 3. 合并与去重逻辑
                for s_item in search_response.results:
                    # 如果 ID 不存在，或者新的相似度分数更高，则更新
                    if (s_item.id not in all_results_dict or
                            s_item.similarity_score > all_results_dict[s_item.id].similarity_score):
                        all_results_dict[s_item.id] = s_item

            except httpx.HTTPStatusError as e:
                logger.error(
                    f"RAG service HTTP error for query '{query_text}': {e.response.status_code} - {e.response.text}")
            except Exception as e:
                logger.exception(f"Failed to query RAG service for '{query_text}'")

        # 4. 分别执行 Question 和 Abstract 的检索
        await perform_search(question, top_k=7, score_threshold=0.3)
        await perform_search(abstract, top_k=3, score_threshold=0.3)

        # 5. 将字典转换回列表并排序（可选：按相似度降序）
        unique_results = sorted(all_results_dict.values(), key=lambda x: x.similarity_score, reverse=True)

        # 6. 转换为下游节点期望的 QA 格式
        qa_list = []
        for idx, item in enumerate(unique_results):
            metadata = (item.metadata or {}).copy()
            metadata.pop("content", None)  # 移除 content 字段以避免冗余

            qa_list.append({
                "index": idx + 1,
                "access_key": item.id,
                "question": item.text,
                "answer": item.content,
                "metadata": metadata or {}
            })

        return qa_list

    async def spec_query(
            self,
            ids: List[str],
            collection_name: Optional[str] = None,
            region_num: Optional[str] = None,
            timeout: float = 60.0
    ) -> List[Dict[str, Any]]:
        """
        根据指定的 ID 列表查询知识信息。

        Args:
            ids: 要查询的向量 ID 列表。
            collection_name: 集合名称 (可选)。
            region_num: 区域编号 (可选)。
            timeout: 超时时间 (可选)。

        Returns:
            List of QA dicts compatible with downstream nodes:
            [
                {
                    "index": 1,
                    "access_key": "...",
                    "question": "...",
                    "answer": "...",
                    "metadata": {...}
                },
                ...
            ]
        """
        if not ids:
            return []

        # 1. 构建请求体
        request_payload = QueryByIdsRequest(
            ids=ids,
            collection_name=collection_name,
            region_num=region_num,
        )

        qa_list = []
        try:
            # 2. 发送 POST 请求
            response = await self.client.post(self.spec_query_base_url,
                                              json=request_payload.model_dump(),
                                              timeout=timeout)
            response.raise_for_status()
            raw_data = response.json()

            # 4. 解析响应数据
            results_data = raw_data.get("data", [])

            for idx, item_data in enumerate(results_data):
                # item_data 是从 Milvus 查询出的原始字典
                metadata = item_data.get("metadata", {}) or {}

                # 从 metadata 中提取 'content' 作为 answer，并将其从 metadata 中移除以避免冗余
                answer = metadata.pop("content", "")

                qa_list.append({
                    "index": idx + 1,
                    "access_key": str(item_data.get("id")),
                    "question": item_data.get("text", ""),
                    "answer": answer,
                    "metadata": metadata
                })

            return qa_list

        except httpx.HTTPStatusError as e:
            logger.error(
                f"RAG service HTTP error for query_by_ids '{ids}': {e.response.status_code} - {e.response.text}"
            )
            return []
        except Exception as e:
            logger.exception(f"Failed to query RAG service by ids '{ids}'")
            return []

    async def close(self):
        await self.client.aclose()
