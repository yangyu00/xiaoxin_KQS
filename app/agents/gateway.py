"""Agent 工具访问 KQS 既有客户端的门面，替代 KAS 的 infra/resources.py。

不新建 httpx 客户端、不新建 GBase 连接池、不新建配置机制：全部复用
AppContext 已装配的 RAGService / ZCClient / NKClient / Settings。

门面对象经 InjectedState 传给工具，不进 GraphState、不进 emit 白名单、
不写 SSE、不做 JSON 序列化。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.settings import Settings
from app.data_acquisition.party_interfaces.nk import NKClient
from app.data_acquisition.party_interfaces.zc import ZCClient
from app.data_acquisition.vector_retrieval.client import RAGService


@dataclass(frozen=True)
class AgentGateway:
    settings: Settings
    rag: RAGService
    zc: ZCClient
    nk: NKClient

    async def spec_query(
        self, ids: list[str], region_num: str | None = None
    ) -> list[dict[str, Any]]:
        """按知识 ID 取回 QA 条目；主 SOP 已在 state 内，只有查其它 ID 才走这里。"""
        return await self.rag.spec_query(ids=ids, region_num=region_num)

    async def query_zhice(self, api_code: str, params: dict[str, Any]) -> dict[str, Any]:
        """智策查询：归一化入参 + 现有 Redis 缓存，返回 {success,data,error}。"""
        return await self.zc.query_normalized(api_code, params)

    async def query_nengkai(self, api_name: str, params: dict[str, Any]) -> dict[str, Any]:
        """能开查询：复用既有 NKClient（含 GBase subsid 查询），返回 {success,data,error}。"""
        return await self.nk.query(api_name, params)
