"""兼容转发层：metadata 解析已统一收敛到
``app/data_acquisition/vector_retrieval/metadata.py``。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.vector_retrieval.metadata import (
    extract_full_code,
    extract_multi_api,
    extract_redirection,
    needs_info_query,
)

__all__ = [
    "extract_redirection",
    "extract_multi_api",
    "extract_full_code",
    "needs_info_query",
]
