"""兼容转发层：实现已迁至 ``app/data_acquisition/vector_retrieval/client.py``。

后续维护请改新模块；本文件只保留旧 import 路径，避免影响既有调用方。
"""
from app.data_acquisition.vector_retrieval.client import RAGService

__all__ = ["RAGService"]
