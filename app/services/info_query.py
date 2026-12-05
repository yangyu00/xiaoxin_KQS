"""兼容转发层：甲方接口查询编排已迁至
``app/data_acquisition/party_interfaces/info_query.py``（并按 zc / nk / 参数拆分子模块）。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.party_interfaces.info_query import InfoQueryService

__all__ = ["InfoQueryService"]
