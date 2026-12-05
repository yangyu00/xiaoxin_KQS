"""向量检索中间件的数据契约（Pydantic v2）。

原位于 ``app/domain/models.py``，实现已迁至本模块；旧路径保留兼容转发。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SearchResultItem(BaseModel):
    """RAG 返回的单个检索结果。"""

    id: str = Field(..., description="向量 ID")
    file_id: str = Field(..., description="文件 ID")
    file_path: str = Field(..., description="文件路径")
    text: str = Field(..., description="问题")
    content: str = Field(..., description="答案")
    metadata: dict[str, Any] | None = Field(None, description="元数据")
    similarity_score: float = Field(..., description="相似度分数")
    distance: float = Field(..., description="距离")
    source: str = Field(..., description="所属集合和分区")


class SearchResponseData(BaseModel):
    """``/getSimilarQA`` 的响应结构。"""

    query: str
    results: list[SearchResultItem]
    total: int
    search_time_ms: float


class QueryByIdsRequest(BaseModel):
    """按 ID 批量查询知识条目的请求体。"""

    ids: list[str] = Field(..., description="向量 ID 列表")
    collection_name: str | None = Field(None, description="集合名称")
    region_num: str | None = Field(None, description="区域编号")
