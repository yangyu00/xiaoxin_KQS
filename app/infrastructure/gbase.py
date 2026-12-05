"""兼容转发层：GBase 连接池已迁至
``app/data_acquisition/party_interfaces/gbase.py``。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.party_interfaces.gbase import GBasePool

__all__ = ["GBasePool"]
