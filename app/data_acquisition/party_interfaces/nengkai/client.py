"""能开 OAuth + 业务接口客户端（由 xiaoxin_KAS/app/services/nengkai/client.py 迁入）。

与 KQS 既有的 nengkai/balance.py / baoyuefei.py 合流为同一套客户端栈：
- 共享 AppContext.http，不新建 httpx 客户端；
- 凭据与地址全部来自 app/core/settings.py，不再硬编码；
- token 按 client_id 缓存、两类业务对称重试 MAX_ATTEMPTS 次。

AppContext 在 lifespan 里通过 set_shared_client 装配一次，薄适配函数经
get_shared_client 取用，NKClient / info_query / answer_generation 均不改。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
from loguru import logger

from app.core.settings import Settings

# 协议常量：与部署环境无关，不放进 Settings / .env
TOKEN_PATH = "/openapi/restOauth2Server/access_token"
MAX_ATTEMPTS = 3
BALANCE_API = ("/openapi/httpService/UserService", "qryAccBalance")
BAOYUEFEI_API = ("/openapi/AccountService", "BLARQryBillCallInfo")
TOKEN_FALLBACK_TTL = 600.0

_shared_client: NengkaiClient | None = None


def set_shared_client(client: NengkaiClient) -> None:
    """由 AppContext 在启动时装配，进程内唯一。"""
    global _shared_client
    _shared_client = client


def get_shared_client() -> NengkaiClient:
    if _shared_client is None:
        raise RuntimeError("能开客户端未初始化，请检查 AppContext.startup()")
    return _shared_client


@dataclass(frozen=True)
class Endpoint:
    base_url: str
    client_id: str
    client_secret: str
    query_path: str
    method: str
    token_path: str = TOKEN_PATH
    max_attempts: int = MAX_ATTEMPTS

    def url(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}{path}"


class NengkaiClient:
    def __init__(self, client: httpx.AsyncClient, settings: Settings) -> None:
        self._client = client
        self._balance = Endpoint(
            settings.NK_BALANCE_BASE_URL,
            settings.NK_BALANCE_CLIENT_ID,
            settings.NK_BALANCE_CLIENT_SECRET,
            *BALANCE_API,
        )
        self._baoyuefei = Endpoint(
            settings.NK_BAOYUEFEI_BASE_URL,
            settings.NK_BAOYUEFEI_CLIENT_ID,
            settings.NK_BAOYUEFEI_CLIENT_SECRET,
            *BAOYUEFEI_API,
        )
        # client_id -> (access_token, 过期时刻 monotonic)
        self._tokens: dict[str, tuple[str, float]] = {}

    async def _token(self, endpoint: Endpoint) -> str:
        now = time.monotonic()
        cached = self._tokens.get(endpoint.client_id)
        if cached and cached[1] > now:
            return cached[0]

        response = await self._client.post(
            endpoint.url(endpoint.token_path),
            data={
                "grant_type": "client_credentials",
                "client_id": endpoint.client_id,
                "client_secret": endpoint.client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response.raise_for_status()
        body = response.json() or {}
        token = body.get("access_token")
        if not token:
            raise RuntimeError("能开 OAuth 未返回 access_token")

        expires_in = body.get("expires_in")
        if expires_in is None:
            ttl = TOKEN_FALLBACK_TTL
        else:
            try:
                ttl = max(float(expires_in) - 60, 30)
            except (TypeError, ValueError):
                ttl = TOKEN_FALLBACK_TTL
        self._tokens[endpoint.client_id] = (str(token), now + ttl)
        return str(token)

    async def query_balance(self, tel: str) -> dict[str, Any]:
        ep = self._balance
        token = await self._token(ep)
        url = (
            f"{ep.url(ep.query_path)}?access_token={token}"
            f"&method={ep.method}&format=json"
        )
        payload = {"TELNUM": str(tel), "VERSION": "1.0.0"}
        headers = {
            "Content-Type": "application/json; charset=gbk",
            "Accept-Encoding": "gzip, deflate",
        }

        for attempt in range(1, ep.max_attempts + 1):
            try:
                response = await self._client.post(url, json=payload, timeout=5.0, headers=headers)
                data = response.json()
                if data.get("res_code") == "0" and data.get("res_desc") == "Success":
                    return data.get("result") or {}
                if data.get("res_code") == "966085" and "销户" in str(data.get("res_desc") or ""):
                    return data
                logger.warning("能开余额接口第 {} 次返回非成功：{}", attempt, data.get("res_desc"))
            except Exception as exc:  # noqa: BLE001
                logger.warning("能开余额接口第 {} 次调用异常：{}", attempt, exc)
            if attempt < ep.max_attempts:
                await asyncio.sleep(min(0.5 * 2 ** (attempt - 1), 2.0))

        self._tokens.pop(ep.client_id, None)  # 失败后不再复用可能已失效的 token
        raise RuntimeError(f"能开余额接口连续 {ep.max_attempts} 次未返回有效数据")

    async def query_baoyuefei(self, tel: str, subsid: str, cycle: str) -> dict[str, Any]:
        ep = self._baoyuefei
        token = await self._token(ep)
        url = f"{ep.url(ep.query_path)}?method={ep.method}&access_token={token}"
        payload = {"TELNUM": str(tel), "SUBSID": str(subsid), "CYCLE": str(cycle)}
        headers = {"charset": "UTF-8", "Content-Type": "application/json"}

        for attempt in range(1, ep.max_attempts + 1):
            try:
                response = await self._client.post(url, json=payload, headers=headers)
                response.raise_for_status()
                data = response.json()
                if str(data.get("res_desc") or "").upper() == "SUCCESS":
                    return data
                logger.warning(
                    "能开包月费接口第 {} 次返回非成功：{}", attempt, data.get("res_desc")
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("能开包月费接口第 {} 次调用异常：{}", attempt, exc)
            if attempt < ep.max_attempts:
                await asyncio.sleep(min(0.5 * 2 ** (attempt - 1), 2.0))

        self._tokens.pop(ep.client_id, None)
        raise RuntimeError(f"能开包月费接口连续 {ep.max_attempts} 次未返回有效数据")
