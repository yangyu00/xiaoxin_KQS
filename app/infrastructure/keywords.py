"""兼容转发层：关键词 / 知识 ID 查询已迁至
``app/data_acquisition/vector_retrieval/keywords_client.py``。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.vector_retrieval.keywords_client import get_ids, get_keywords

__all__ = ["get_keywords", "get_ids"]
