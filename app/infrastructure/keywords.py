"""关键词 / 知识 ID 查询函数的 re-export 入口。"""
from app.data_acquisition.vector_retrieval.keywords_client import get_ids, get_keywords

__all__ = ["get_keywords", "get_ids"]
