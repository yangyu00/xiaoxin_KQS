"""智策中枢接口（zc）查询客户端。

策略：本项目侧尽可能全量下发 businessInfo 参数，用不到的参数由接口接收方自行过滤；
因此本模块不维护「每个 api_code 需要哪些入参」的白名单。

主链路（InfoQueryService）与 Agent 链路（AgentGateway）共用同一个 ``query`` 入口：
请求体构造、按 api_code 的时间归一化、缓存键、上游错误码检查集中在本类；
图表重整由 app/domain/zhice_params.py 的纯函数供调用方按需使用。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict

import httpx
from loguru import logger

from app.domain.zhice_params import build_zhice_payload
from app.infrastructure.http import TimeoutPolicies, get_shared_client
from app.infrastructure.redis_client import RedisClient

# 仅用于独立调用的本地占位值；生产值由 AppContext 经 InfoQueryService 注入。
DEFAULT_ZC_URL = "http://localhost:8002"
DEFAULT_ZC_TIMEOUT = 300
DEFAULT_STAFF_NO = "00000000"


class ZCClient:
    def __init__(
        self,
        *,
        cache: RedisClient,
        base_url: str = DEFAULT_ZC_URL,
        timeout: int = DEFAULT_ZC_TIMEOUT,
        staff_no: str = DEFAULT_STAFF_NO,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        # 配置、缓存与连接池全部由 AppContext 注入；不在服务内部自建 RedisClient（脱离 aclose() 生命周期）。
        self.base_url = base_url
        self.timeout = timeout
        self._staff_no = staff_no
        self.cache = cache
        self.api_client = client or get_shared_client()

    @staticmethod
    def _cache_key(payload: Dict[str, Any]) -> str:
        """按最终请求体生成缓存键。

        旧实现按入参字符串拼接（不含 operid / staffNo），且主链路与 Agent 链路
        各算一份键、同一业务查询在 Redis 里缓存两次。统一后两条链路共用一份键，
        归一化后的时间窗、staffNo、operid 全部参与摘要，换工号 / 编号不会串用结果。
        """
        digest = hashlib.md5(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return f"info_query:{digest}"

    async def query(self, api_code: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """智策查询唯一入口（主链路 / Agent 链路共用）。

        ``params`` 为全量入参字典（含 ``time_tj``、``operid`` 等）；
        ``build_zhice_payload`` 负责按 api_code 做时间归一化并组装 businessInfo
        （``time_tj`` 只用于推导时间窗，不进 businessInfo）。

        Returns:
            {
                "success": bool,
                "data": {...} or None,
                "error": str or None
            }
        """
        payload = build_zhice_payload(api_code, params, staff_no=self._staff_no)
        cache_key = self._cache_key(payload)

        # === 1. 查询前：尝试从 Redis 获取缓存 ===
        try:
            cached_result = await self.cache.get(cache_key)
            if cached_result is not None:
                logger.info("缓存命中: {}", cache_key)
                return cached_result
        except Exception as exc:  # noqa: BLE001 - 缓存异常降级为直接调用接口
            logger.error("读取缓存失败，降级为直接调用接口: {}", exc)

        logger.info("缓存未命中，调用实际接口: {}", cache_key)

        # === 2. 接口查询逻辑 ===
        try:
            logger.info("调用智测中枢信息接口: {}", api_code)
            logger.info("智测中枢信息接口参数: {}", payload)
            response = await self.api_client.post(
                self.base_url,
                json=payload,
                timeout=TimeoutPolicies.INFO_QUERY.timeout(total=self.timeout),
            )
            response.raise_for_status()
            body = response.json()
            # 上游业务失败码：两条链路统一识别，不再把 {"code": "-1"} 当成功结果回填。
            if str(body.get("code")) == "-1":
                raise RuntimeError(str(body.get("msg") or "智策上游返回失败"))

            response_data = {
                "success": True,
                "data": body.get("result", {}),
                "error": None,
            }

            # === 3. 查询后：将结果存入 Redis 缓存 ===
            try:
                await self.cache.set(cache_key, response_data)
                logger.debug("缓存已保存: {}", cache_key)
            except Exception as cache_err:  # noqa: BLE001 - 缓存失败不影响主流程
                logger.warning("保存缓存失败，但不影响主流程: {}", cache_err)
            return response_data
        except Exception as exc:  # noqa: BLE001
            logger.exception("调用接口 {} 失败", api_code)
            return {
                "success": False,
                "data": None,
                "error": f"用户信息查询异常: {exc}",
            }

    async def close(self) -> None:
        """共享连接池由 AppContext.aclose() 统一释放；本方法保留为空操作以兼容既有调用链。"""
        return None
