"""兼容转发层：向量检索中间件的数据契约已迁至
``app/data_acquisition/vector_retrieval/models.py``。

后续维护请改新模块；本文件只保留旧 import 路径（API 层与 get_similar_qa 仍可正常引用）。
"""
from app.data_acquisition.vector_retrieval.models import (
    QueryByIdsRequest,
    SearchResponseData,
    SearchResultItem,
)

__all__ = ["SearchResultItem", "SearchResponseData", "QueryByIdsRequest"]
