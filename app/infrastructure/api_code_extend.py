"""兼容转发层：接口编码扩展查询已迁至
``app/data_acquisition/party_interfaces/api_code_extend.py``。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.party_interfaces.api_code_extend import get_api_code_extend

__all__ = ["get_api_code_extend"]
