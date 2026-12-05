"""兼容转发层：能开余额业务已迁至
``app/data_acquisition/party_interfaces/nengkai/balance.py``。

后续维护请改新模块；本文件只保留旧 import 路径。
"""
from app.data_acquisition.party_interfaces.nengkai.balance import (
    get_balance_data,
    get_nengkai_balance_data,
    get_nengkai_token,
)

__all__ = ["get_balance_data", "get_nengkai_balance_data", "get_nengkai_token"]
