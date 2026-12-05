"""兼容转发层：实现已迁至 ``app/data_acquisition/vector_retrieval/retrieved_add.py``。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService

__all__ = ["RetrievedAddService"]
