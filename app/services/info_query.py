"""甲方接口查询编排：按 metadata 分派 zc / nk / 多接口，并发取数并回填 ref_info。

业务编排属于 ``services`` 层，取数实现留在 ``data_acquisition/party_interfaces``：

- 参数提取与组装 → ``services/parameters.py``
- 智策中枢接口 → ``zc.py``
- 能开接口 → ``nk.py``
- GBase / 能开各业务 → ``gbase.py`` / ``nengkai/``
"""
import asyncio
from typing import Any, Dict, List, Optional, Tuple

import httpx
from loguru import logger

from app.core.tasks import spawn
from app.data_acquisition.party_interfaces.nengkai.client import NengkaiClient
from app.data_acquisition.party_interfaces.nk import NKClient
from app.data_acquisition.party_interfaces.zc import (
    DEFAULT_STAFF_NO,
    DEFAULT_ZC_TIMEOUT,
    DEFAULT_ZC_URL,
    ZCClient,
)
from app.domain.zhice_params import chart_of
from app.infrastructure.redis_client import RedisClient
from app.services.parameters import QueryParameterBuilder


class InfoQueryService:
    def __init__(
        self,
        llm_client,
        gbase=None,
        redis: RedisClient | None = None,
        nengkai: NengkaiClient | None = None,
        http: httpx.AsyncClient | None = None,
        zc_base_url: str = DEFAULT_ZC_URL,
        staff_no: str = DEFAULT_STAFF_NO,
        timeout: int = DEFAULT_ZC_TIMEOUT,
    ):
        super().__init__()
        if redis is None:
            raise ValueError("InfoQueryService 需要由 AppContext 注入 RedisClient")
        self.gbase = gbase
        self.llm_client = llm_client
        # 配置、缓存与连接池均由 AppContext 注入
        self.redis = redis
        self.parameters = QueryParameterBuilder()
        self.zc_client = ZCClient(
            base_url=zc_base_url,
            timeout=timeout,
            staff_no=staff_no,
            cache=self.redis,
            client=http,
        )
        self.nk_client = NKClient(gbase=gbase, nengkai=nengkai)

    async def _safe_query(self, query_func, **kwargs):
        """
        封装单个查询，确保并发时的错误被捕获并返回友好格式
        """
        try:
            result = await query_func(**kwargs)
            # 假设 query_func 返回的是 {"success": bool, "data": ..., "error": ...}
            if result.get("success"):
                return result["data"]
            else:
                return f"查询失败: {result.get('error', '未知错误')}"
        except Exception as e:
            logger.exception(f"并发查询执行异常: {str(e)}")
            return f"执行异常: {str(e)}"

    async def enrich_qa_with_info(
            self,
            original_question: str,
            qa_list: List[Dict],
            index_key: str,
            retrieved_qa: List[Dict],
            extracted_info: Optional[Dict],
            region_num: Optional[str],
            create_time: Optional[str],
            user_id: Optional[str],
            session_id: Optional[str],
            cached_phone: Optional[str] = None,
            time_info: Optional[Dict[str, str]] = None,
    ) -> Tuple[List[Dict], Dict, Dict, Optional[str]]:
        """
        批量为 QA 条目注入 ref_info 字段。
        号码口径统一：优先用 preprocess 节点传来的 cached_phone（模型抽取 / 文本正则兜底 / Redis 历史），
        缺失时依次回退 extracted_info.phone、原始问题正则兜底；后续所有查询参数共用该值。
        """
        extracted_info = extracted_info or {}

        # 1) 号码口径统一 + 回写 extracted_info.phone
        cached_phone, extracted_info = self.parameters.resolve_phone(
            cached_phone, extracted_info, original_question
        )

        if time_info is None:
            # 未预取（如历史快捷路径）或预取失败：本地解析
            time_info = await self.parameters.parse_time_range(
                self.llm_client, original_question, extracted_info, create_time
            )
        else:
            # 请求体构造时的时间归一化由 domain 纯函数返回副本、不改写入参；
            # 这里仍做一层拷贝，避免预取结果对象在并发/复用场景被污染。
            time_info = dict(time_info)
        retrieved_map = self.parameters.build_retrieved_map(retrieved_qa)

        # --- 第一阶段：数据准备与分组 ---
        api_to_items, index_to_api = self.parameters.collect_api_groups(
            qa_list, index_key, retrieved_map
        )

        # --- 第二阶段：数据汇总 ---
        cycle = self.parameters.compute_cycle(time_info)

        # 智策参数（全量提取）
        zc_query_parameter = self.parameters.build_zc_query_parameter(
            user_id=user_id,
            cached_phone=cached_phone,
            region_num=region_num,
            time_info=time_info,
            extracted_info=extracted_info,
            cycle=cycle,
        )

        # 能开参数
        nk_query_parameter = self.parameters.build_nk_query_parameter(cached_phone, cycle)

        # --- 第三阶段：并发查询执行 ---
        api_results: Dict[str, Any] = {}

        api_tasks: Dict[str, asyncio.Task] = {}

        for api_full_code in api_to_items:
            # 智策接口处理逻辑
            if api_full_code.startswith("接口-") and api_full_code != "接口-多接口":
                pure_code = api_full_code.replace("接口-", "", 1)
                # 全量 12 项参数直接交给 ZCClient.query：按 api_code 的时间归一化、
                # businessInfo 组装、缓存键与错误码检查都在客户端内部统一处理。
                # 注意 zc_query_parameter 本身保持未归一的原始口径（写进 SSE logs /
                # 传给 agent 的那份）。
                task = spawn(
                    self._safe_query(
                        self.zc_client.query,
                        api_code=pure_code,
                        params=zc_query_parameter,
                    )
                )
                api_tasks[api_full_code] = task

            # 多接口处理逻辑
            elif api_full_code == "接口-多接口":
                api_results[api_full_code] = "多接口类型"

            elif api_full_code.startswith("能开-"):
                pure_code = api_full_code.replace("能开-", "", 1)
                task = spawn(
                    self._safe_query(
                        self.nk_client.query,
                        api_name=pure_code,
                        params=nk_query_parameter,
                    )
                )
                api_tasks[api_full_code] = task

            else:
                api_results[api_full_code] = "未知接口类型"

        if api_tasks:
            try:
                task_results = await asyncio.gather(*api_tasks.values(), return_exceptions=True)

                for (api_code, task_obj), result in zip(api_tasks.items(), task_results):
                    if isinstance(result, Exception):
                        logger.error(f"并发查询 {api_code} 时发生未捕获异常: {result}")
                        api_results[api_code] = f"并发异常: {str(result)}"
                    else:
                        api_results[api_code] = self._reshape_result(api_code, result)
            finally:
                # 客户端断连 / 上游节点被取消时，显式取消仍在途的接口查询；
                # 任务已由 spawn() 登记到请求级注册表，HTTP 层的
                # cancel_request_tasks() 会统一 await 回收，不把活协程留给事件循环。
                # 此处不 await，避免干扰取消传播。
                for task in api_tasks.values():
                    if not task.done():
                        task.cancel()

        # --- 第四阶段：结果回填 ---
        enriched = []
        for item in qa_list:
            idx = item.get(index_key)
            api_code = index_to_api.get(idx)
            ref_info = api_results.get(api_code) if api_code is not None else "该问题无需查询用户信息"
            enriched.append({**item, "ref_info": ref_info, "api_code": api_code})

        # 只有 session_id 与号码都存在时才写 Redis 历史映射；
        # 无 session_id 不影响本轮使用，也不把 None / 空串写成缓存值。
        if session_id and cached_phone:
            await self.redis.set(session_id, cached_phone)

        return enriched, zc_query_parameter, nk_query_parameter, cached_phone

    @staticmethod
    def _reshape_result(api_full_code: str, value: Any) -> Any:
        """把上游结果转成展示层结构（图表）；错误降级文本原样透传。

        图表策略只此一处（domain 的 chart_of 是唯一实现），主链路与 Agent 链路
        不再各自维护一份重整逻辑；无图表需求的接口原样返回。
        """
        if not isinstance(value, (dict, list)):
            return value
        pure_code = api_full_code.removeprefix("接口-")
        chart = chart_of(pure_code, value)
        return chart if chart is not None else value

    async def close(self):
        await self.zc_client.close()
