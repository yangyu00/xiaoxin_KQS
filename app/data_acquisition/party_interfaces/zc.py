"""智策中枢接口（zc）查询客户端。

策略：本项目侧尽可能全量下发 businessInfo 参数，用不到的参数由接口接收方自行过滤；
因此本模块不维护「每个 api_code 需要哪些入参」的白名单，只负责组装、缓存与结果重整。
"""
from typing import Any, Dict, Optional

import hashlib
import json

import httpx
from loguru import logger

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
        # 配置、缓存与连接池全部由 AppContext 注入，不再读取全局 settings 单例、
        # 也不在服务内部自建 RedisClient（脱离 aclose() 生命周期）。
        self.base_url = base_url
        self.timeout = timeout
        self._staff_no = staff_no
        self.cache = cache
        self.api_client = client or get_shared_client()
        # 共享连接池由 AppContext 统一关闭
        self._owns_client = False

    @staticmethod
    async def _get_cache_key(api_code: str, phone: Optional[str],
                             region_num: Optional[str], start_time: Optional[str],
                             end_time: Optional[str], time_jf: Optional[str],
                             prodid: Optional[str], prodname: Optional[str],
                             errinfo: Optional[str], inv_id: Optional[str],
                             cycle: Optional[str]) -> str:
        """生成缓存键"""
        params = f"{api_code}:{phone or ''}:{region_num or ''}:{start_time or ''}:{end_time or ''}:{time_jf or ''}:{prodid or ''}:{prodname or ''}:{errinfo or ''}:{inv_id or ''}:{cycle or ''}"
        return f"info_query:{params}"

    async def _process_yesy_zjyebd(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """
        专门处理 api_code 为 YESY_ZJYEBD 的返回数据，进行结构重整。
        Args:
            result: 从上游接口获取的原始数据。

        Returns:
            重整后的数据字典。
        """
        # 1. 初始化目标结构
        re_result = {
            "charts": {
                "name": "余额趋势变化图",
                "maxValue": None,
                "x": [],
                "y": [
                    {
                        "name": "余额",
                        "data": []
                    },
                ],
            },
            "api_data": {}
        }

        # 2. 根据逻辑填充数据
        change_balance_list = result.get('CHANGE_BALANCE', [])
        if isinstance(change_balance_list, list):
            for row in change_balance_list:
                re_result['charts']['x'].append(row.get('日期'))
                re_result['charts']['y'][0]['data'].append(row.get('期初余额'))
            # 将原始数据也存入 api_data
            re_result['api_data']['CHANGE_BALANCE'] = change_balance_list

        return re_result

    async def query(self,
                    user_id: str,
                    api_code: str,
                    phone: Optional[str],
                    region_num: Optional[str],
                    start_time: Optional[str],
                    end_time: Optional[str],
                    time_jf: Optional[str],
                    prodid: Optional[str],
                    prodname: Optional[str],
                    errinfo: Optional[str],
                    inv_id: Optional[str],
                    cycle: Optional[str],
                    staff_no: str = "00000000") -> Dict[str, Any]:
        """
        调用用户信息查询接口。
        Args:
            user_id: 入参工号,
            api_code: 接口编码（如 "XXXX"）
            phone: 用户手机号
            region_num: 区域编码
            staff_no: 固定的编号，"00000000"
            start_time: 查询开始时间
            end_time: 查询截至时间
            time_jf: 查询缴费时间
            prodid: 产品ID编码
            prodname: 产品名称（硬编码正则：优先取「包[]」内容，否则取第一个「奖品[]」内容）
            errinfo: 自定义错误信息
            inv_id: 资源序号
            cycle: 账期日期 YYYYMM01

        Returns:
            {
                "success": bool,
                "data": {...} or None,
                "error": str or None
            }
        """
        # === 1. 查询前：尝试从 Redis 获取缓存 ===
        cache_key = await self._get_cache_key(api_code, phone, region_num, start_time, end_time, time_jf,
                                              prodid, prodname, errinfo, inv_id, cycle)

        try:
            cached_result = await self.cache.get(cache_key)
            if cached_result is not None:
                logger.info(f"缓存命中: {cache_key}")
                return cached_result
        except Exception as e:
            logger.error(f"读取缓存失败，降级为直接调用接口: {str(e)}")

        logger.info(f"缓存未命中，调用实际接口: {cache_key}")

        # === 2. 接口查询逻辑：全量下发 businessInfo ===
        payload = {
            "staffNo": staff_no,
            "apiCode": api_code,
            "businessInfo": {
                "operid": user_id,
                "servnumber": phone,
                "region": region_num,
                "starttime": start_time,
                "endtime": end_time,
                "time_jf": time_jf,
                "prodid": prodid,
                "prodname": prodname,
                "errinfo": errinfo,
                "inv_id": inv_id,
                "cycle": cycle

            }
        }

        try:
            logger.info(f"调用智测中枢信息接口: {api_code}")
            logger.info(f"智测中枢信息接口参数: {payload}")
            response = await self.api_client.post(
                self.base_url,
                json=payload,
                timeout=TimeoutPolicies.INFO_QUERY.timeout(total=self.timeout),
            )
            response.raise_for_status()
            result = response.json()

            # === 针对特定 api_code 进行数据重整 ===
            final_result_data = result.get("result")
            if "YESY_ZJYEBD" in api_code:
                final_result_data = await self._process_yesy_zjyebd(result.get("result", {}))

            response_data = {
                "success": True,
                "data": final_result_data,
                "error": None
            }

            # === 3. 查询后：将结果存入 Redis 缓存 ===
            try:
                await self.cache.set(cache_key, response_data)
                logger.debug(f"缓存已保存: {cache_key}")
            except Exception as cache_err:
                logger.warning(f"保存缓存失败，但不影响主流程: {str(cache_err)}")

            return response_data

        except Exception as e:
            logger.exception(f"调用接口 {api_code} 失败")
            return {
                "success": False,
                "data": None,
                "error": f"用户信息查询异常: {str(e)}"
            }

    async def query_normalized(
        self, api_code: str, params: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Agent 工具入口：按 api_code 归一化入参后查询，复用 Redis 缓存。

        与 ``query`` 返回同形态 ``{success, data, error}``；请求体构造由
        app/domain/zhice_params.py 的纯函数负责（含按 api_code 的时间归一化）。
        """
        from app.domain.zhice_params import build_zhice_payload

        payload = build_zhice_payload(api_code, params, staff_no=self._staff_no)
        digest = hashlib.md5(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        cache_key = f"info_query:{digest}"

        try:
            cached_result = await self.cache.get(cache_key)
            if cached_result is not None:
                logger.info("缓存命中: {}", cache_key)
                return cached_result
        except Exception as exc:  # noqa: BLE001
            logger.error("读取缓存失败，降级为直接调用接口: {}", exc)

        try:
            logger.info("调用智测中枢信息接口(归一化): {}", api_code)
            response = await self.api_client.post(
                self.base_url,
                json=payload,
                timeout=TimeoutPolicies.INFO_QUERY.timeout(total=self.timeout),
            )
            response.raise_for_status()
            body = response.json()
            if str(body.get("code")) == "-1":
                raise RuntimeError(str(body.get("msg") or "智策上游返回失败"))
            response_data = {
                "success": True,
                "data": body.get("result", {}),
                "error": None,
            }
            try:
                await self.cache.set(cache_key, response_data)
            except Exception as cache_err:  # noqa: BLE001
                logger.warning("保存缓存失败，但不影响主流程: {}", cache_err)
            return response_data
        except Exception as exc:  # noqa: BLE001
            logger.exception("调用接口 {} 失败", api_code)
            return {"success": False, "data": None, "error": f"用户信息查询异常: {exc}"}

    async def close(self) -> None:
        if self._owns_client:
            await self.api_client.aclose()
