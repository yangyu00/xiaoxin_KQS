"""甲方接口查询编排：按 metadata 分派 zc / nk / 多接口，并发取数并回填 ref_info。

原位于 ``app/services/info_query.py``。拆分后本文件只做编排：
- 参数提取与组装 → ``parameters.py``
- 智策中枢接口 → ``zc.py``
- 能开接口 → ``nk.py``
- GBase / 能开各业务 → ``gbase.py`` / ``nengkai/``

对外接口 ``InfoQueryService.enrich_qa_with_info`` 的入参、返回值与状态字段保持不变。
"""
from typing import Any, Dict, List, Optional, Tuple
import asyncio

from loguru import logger

from app.core.settings import settings
from app.infrastructure.redis_client import redis_client

from .nk import NKClient
from .parameters import QueryParameterBuilder
from .zc import ZCClient


class InfoQueryService:
    def __init__(self, llm_client, gbase=None):
        super().__init__()
        self.gbase = gbase
        self.llm_client = llm_client
        self.parameters = QueryParameterBuilder()
        self.zc_client = ZCClient()
        self.nk_client = NKClient(gbase=gbase)

        # 兼容原有属性（当前代码未直接使用，保留供排障与后续扩展）
        self.zc_base_url = settings.ZC_USER_INFO_API_URL
        self.sql_base_url_dict = {
            "product": settings.PROD_USER_INFO_API_URL,
            "bill": settings.BILL_USER_INFO_API_URL
        }
        self.api_client = self.zc_client.api_client

    async def zc_query(self, *args, **kwargs) -> Dict[str, Any]:
        """兼容旧调用：转发到 ZCClient.query。"""
        return await self.zc_client.query(*args, **kwargs)

    async def nk_query(self, *args, **kwargs) -> Dict[str, Any]:
        """兼容旧调用：转发到 NKClient.query。"""
        return await self.nk_client.query(*args, **kwargs)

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

        time_info = await self.parameters.parse_time_range(
            self.llm_client, original_question, extracted_info, create_time
        )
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
        # 1. 初始化结果字典
        api_results: Dict[str, Any] = {}

        # 2. 创建任务
        api_tasks: Dict[str, asyncio.Task] = {}

        for api_full_code in api_to_items:
            # 智策接口处理逻辑
            if api_full_code.startswith("接口-") and api_full_code != "接口-多接口":
                pure_code = api_full_code.replace("接口-", "", 1)
                # 针对特殊接口的时间参数重整
                self.parameters.adjust_time_for_api_code(pure_code, time_info)

                task = asyncio.create_task(
                    self._safe_query(
                        self.zc_query,
                        api_code=pure_code,
                        user_id=user_id if user_id is not None else "",
                        phone=cached_phone if cached_phone is not None else "",
                        region_num=region_num if region_num is not None else "999",
                        start_time=time_info.get("starttime", ""),
                        end_time=time_info.get("endtime", ""),
                        time_jf=time_info.get("time_jf", ""),
                        prodid=extracted_info.get("prodid", ""),
                        prodname=extracted_info.get("prodname", ""),
                        errinfo=extracted_info.get("errinfo", ""),
                        inv_id=extracted_info.get("inv_id", ""),
                        cycle=cycle
                    )
                )
                api_tasks[api_full_code] = task

            # 多接口处理逻辑
            elif api_full_code == "接口-多接口":
                api_results[api_full_code] = "多接口类型"

            elif api_full_code.startswith("能开-"):
                pure_code = api_full_code.replace("能开-", "", 1)
                task = asyncio.create_task(
                    self._safe_query(
                        self.nk_query,
                        api_name=pure_code,
                        params=nk_query_parameter,
                    )
                )
                api_tasks[api_full_code] = task

            else:
                api_results[api_full_code] = "未知接口类型"

        # 3. 并发等待结果
        if api_tasks:
            task_results = await asyncio.gather(*api_tasks.values(), return_exceptions=True)

            # 4. 结果回填
            for (api_code, task_obj), result in zip(api_tasks.items(), task_results):
                if isinstance(result, Exception):
                    logger.error(f"并发查询 {api_code} 时发生未捕获异常: {result}")
                    api_results[api_code] = f"并发异常: {str(result)}"
                else:
                    api_results[api_code] = result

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
            await redis_client.set(session_id, cached_phone)

        return enriched, zc_query_parameter, nk_query_parameter, cached_phone

    async def close(self):
        await self.zc_client.close()
