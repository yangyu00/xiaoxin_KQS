from datetime import datetime, timedelta
import asyncio
import httpx
from typing import Dict, Any, Optional, List, Tuple
from loguru import logger
from app.core.settings import settings
from app.infrastructure.nengkai.baoyuefei import get_subsid_by_tel, get_baoyuefei_data
from app.infrastructure.nengkai.balance import get_balance_data
from app.infrastructure.redis_client import redis_client
from app.infrastructure.phone import extract_first_phone


class InfoQueryService:
    def __init__(self, llm_client, gbase=None):
        super().__init__()
        self.gbase = gbase
        self.zc_base_url = settings.ZC_USER_INFO_API_URL
        self.sql_base_url_dict = {
            "product": settings.PROD_USER_INFO_API_URL,
            "bill": settings.BILL_USER_INFO_API_URL
        }
        self.api_client = httpx.AsyncClient(timeout=settings.INFO_QUERY_TIMEOUT)
        self.llm_client = llm_client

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

    async def nk_query(self, api_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """
        调用能开查询接口。
        """
        try:
            logger.info(f"调用能开接口: {api_name}")
            logger.info(f"能开接口可调用参数: {params}")
            data = {}
            if api_name == "baoyuefei":
                tel = params.get("TELNUM")
                cycle = params.get("CYCLE")

                # 通过手机号查询 subsid
                logger.info(f"正在通过手机号 {tel} 查询 subsid...")
                subsid = await get_subsid_by_tel(tel, self.gbase)

                if not subsid:
                    return {
                        "success": False,
                        "data": None,
                        "error": f"未能根据手机号 {tel} 查询到有效的 subsid"
                    }

                logger.info(f"查询到 subsid: {subsid}")

                # 获取包月费数据
                data = await get_baoyuefei_data(tel, subsid, cycle)

            if api_name == "balance":
                tel = params.get("TELNUM")
                # 获取最新余额数据
                data = await get_balance_data(tel)

            return {
                "success": True,
                "data": data,
                "error": None
            }

        except Exception as e:
            logger.exception(f"调用接口 {api_name} 失败")
            return {
                "success": False,
                "data": None,
                "error": f"用户信息查询异常: {str(e)}"
            }

    async def zc_query(self,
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
            prodname: 产品名称（取方括号内容中含中文的最后一项）
            errinfo: 自定义错误信息
            inv_id: 资源序号
            cycle: 账期日期 YYYYMMDD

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
            cached_result = await redis_client.get(cache_key)
            if cached_result is not None:
                logger.info(f"缓存命中: {cache_key}")
                return cached_result
        except Exception as e:
            logger.error(f"读取缓存失败，降级为直接调用接口: {str(e)}")

        logger.info(f"缓存未命中，调用实际接口: {cache_key}")

        # === 2. 接口查询逻辑 ===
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
            response = await self.api_client.post(self.zc_base_url, json=payload)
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
                await redis_client.set(cache_key, response_data)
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

    @staticmethod
    def _extract_full_code(metadata: Dict[str, Any]) -> Optional[str]:
        """从 metadata 中提取 '接口-XXXX' 或 '能开-XXXX' 格式的完整标识"""
        query_interface = metadata.get("查询sql/接口", "")
        if isinstance(query_interface, str):
            # 检查是否以 接口- 或 能开- 开头
            if query_interface.startswith("接口-") or query_interface.startswith("能开-"):
                return query_interface  # 返回完整字符串，如 "接口-ABDDYC"

        is_multi_interface = True if metadata.get("多接口", None) is not None else False
        if is_multi_interface:
            return "接口-多接口"

        return None

    @staticmethod
    def _build_retrieved_map(retrieved_qa: List[Dict]) -> Dict[int, Dict]:
        """构建 index -> retrieved_qa_item 的映射"""
        return {item["index"]: item for item in retrieved_qa}

    @staticmethod
    def _extract_phone(extracted_info: Optional[Dict]) -> Optional[str]:
        """
        从 extracted_info (dict) 中提取手机号。
        - 若 extracted_info 为 None，返回 None；
        - 若 'phone' 字段不存在，返回 None；
        - 若 'phone' 是列表，取第一个元素；
        - 若 'phone' 是字符串，直接使用；
        - 最后去除首尾空格，若为空则返回 None。
        """
        if not isinstance(extracted_info, dict):
            return None

        phone = extracted_info.get("phone")

        # 处理列表情况：取第一个值
        if isinstance(phone, list):
            if len(phone) > 0:
                phone = phone[0]
            else:
                return None

        # 处理字符串情况
        if isinstance(phone, str):
            phone = phone.strip()
            return phone if phone else None

        return None

    def _validate_and_correct_time(self, time_data: Dict[str, str]) -> Dict[str, str]:
        """
        校验并修正时间数据，确保开始时间和结束时间不超过当前系统时间。
        如果时间在未来，则进行修正。

        Args:
            time_data: 包含 'starttime' 和 'endtime' 的字典。

        Returns:
            修正后的时间数据字典。
        """
        # 创建副本以避免修改原始输入
        corrected_data = time_data.copy()
        current_time = datetime.now()

        # 校验并修正 starttime
        if "starttime" in corrected_data and corrected_data["starttime"]:
            try:
                start_time_obj = datetime.strptime(corrected_data["starttime"], "%Y-%m-%d %H:%M:%S")
                if start_time_obj > current_time:
                    logger.warning(f"解析出的开始时间 {corrected_data['starttime']} 在未来，已修正为当前日期的 00:00:00")
                    corrected_data["starttime"] = current_time.strftime("%Y-%m-%d 00:00:00")
            except (ValueError, TypeError) as e:
                logger.warning(f"开始时间格式解析异常，跳过校验: {e}")

        # 校验并修正 endtime
        if "endtime" in corrected_data and corrected_data["endtime"]:
            try:
                end_time_obj = datetime.strptime(corrected_data["endtime"], "%Y-%m-%d %H:%M:%S")
                if end_time_obj > current_time:
                    logger.warning(f"解析出的结束时间 {corrected_data['endtime']} 在未来，已修正为当前系统时间")
                    corrected_data["endtime"] = current_time.strftime("%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError) as e:
                logger.warning(f"结束时间格式解析异常，跳过校验: {e}")

        return corrected_data

    async def _parse_time_range(self, original_question: str,
                                extracted_info: Optional[Dict],
                                create_time: Optional[str]) -> Dict[str, str]:
        """
        从 extracted_info (dict) 中提取时间。
        调用大模型解析时间范围
        """
        # 1. 获取当前时间、确定需提取的时间参数
        now = datetime.now()
        current_datetime_str = now.strftime("%Y-%m-%d %H:%M:%S")
        fallback = {
            "starttime": "",
            "endtime": "",
            "time_jf": "",
            "time_tj": "",
        }

        # 2. 尝试解析工单时间 create_time，若格式为 YYYY-MM-DD HH:mm:ss 则替换兜底基准日期
        if create_time and isinstance(create_time, str):
            try:
                fallback["endtime"] = create_time
                parsed_create_time = datetime.strptime(create_time.strip(), "%Y-%m-%d %H:%M:%S")
                fallback["starttime"] = (parsed_create_time - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass

        # 3. 如果提取用户问题信息失败 或 用户问题中不存在有效的时间描述，直接返回兜底数据（避免无效调用LLM）
        if not isinstance(extracted_info, dict):
            return fallback

        extracted_time = extracted_info.get("time", [])

        if not extracted_time:
            return fallback

        # 4. 构建 System Prompt
        system_prompt = """
你是一个精准的时间解析助手。你的任务是根据用户提供的“原始问题”、“提取的时间描述”和“当前系统时间”，计算出对应的标准时间范围及相关业务时间点。
请严格遵守以下规则：

1. **输入信息**：
   - 用户原始问题：包含完整的语境。
   - 提取的时间描述：从问题中识别出的时间关键词列表。
   - 当前系统时间：用于推算相对时间（如“昨天”、“至今”）。

2. **日期推算逻辑**：
   - **相对时间**：如“昨天”、“前天”、“上个月”，基于“当前系统时间”倒推。
   - **模糊时间**：如“3月20日”，年份默认为当前年份；如“5月”，年份默认为当前年份，starttim为为该月第一天，endtime为该月最后一天。
   - **特殊词“至今”**：结束时间 (endtime) 统一解析为当前系统时间的日期。

3. **字段提取与格式要求**：
   - **starttime / endtime**：
     - 格式：`YYYY-MM-DD HH:mm:ss`
     - 规则：无论解析出的日期是哪一天，starttime 始终为 `00:00:00`，endtime 始终为 `23:59:59`。
   - **time_jf (缴费时间)**：
     - 格式：`YYYYMMDD`
     - 规则：从“用户原始问题”中提取明确的缴费时间点。如果未提及或仅提及月份，返回空字符串 `""`。
   - **time_tj (停机时间)**：
     - 格式：`YYYYMMDD`
     - 规则：从“用户原始问题”中提取明确的停机时间点。如果未提及或仅提及月份，返回空字符串 `""`。

4. **输出格式**：
   - 必须且只能返回一个合法的 JSON 对象。
   - 不要包含 Markdown 标记（如 ```json），不要包含解释性文字。
   - JSON 格式示例：{"starttime": "...", "endtime": "...", "time_jf": "...", "time_tj": "..."}

---
示例参考（假设当前时间是 2026-08-21 22:12:48）：
1. 输入：
   - 原始问题："19861968035从2025年11月份就未交清欠费，至今一直未停机"
   - 提取的时间描述：["2025年11月"]
   输出：{"starttime": "2025-11-01 00:00:00", "endtime": "2026-08-21 23:59:59", "time_jf": "", "time_tj": ""}

2. 输入：
   - 原始问题："用户在3月5日停机的时候欠费很多钱"
   - 提取的时间描述：["3月5日"]
   输出：{"starttime": "2026-03-05 00:00:00", "endtime": "2026-03-05 23:59:59", "time_jf": "", "time_tj": "20260305"}

3. 输入：
   - 原始问题："用户5月余额变化情况"
   - 提取的时间描述：["5月"]
   输出：{"starttime": "2026-05-01 00:00:00", "endtime": "2026-05-31 23:59:59", "time_jf": "", "time_tj": ""}
"""

        # 5. 构建 User Input
        user_input = f"""
原始问题：{original_question}
提取的时间描述：{extracted_time}
当前系统时间：{current_datetime_str}

请根据上述规则输出 JSON 结果。
    """

        # 6. 调用 LLM
        result = await self.llm_client._invoke_json(
            system_prompt=system_prompt,
            user_input=user_input,
            fallback=fallback
        )

        # 如果 fallback 中的 starttime 和 endtime 均不为空(说明存在工单时间)，则与 result 中的时间对比，取最大范围
        if fallback.get("starttime") and fallback.get("endtime"):
            try:
                # 将字符串时间转换为 datetime 对象以便比较
                fallback_start = datetime.strptime(fallback["starttime"], "%Y-%m-%d %H:%M:%S")
                fallback_end = datetime.strptime(fallback["endtime"], "%Y-%m-%d %H:%M:%S")
                result_start = datetime.strptime(result.get("starttime", ""), "%Y-%m-%d %H:%M:%S")
                result_end = datetime.strptime(result.get("endtime", ""), "%Y-%m-%d %H:%M:%S")

                # 取最早的开始时间
                final_start = min(fallback_start, result_start)
                # 取最晚的结束时间
                final_end = max(fallback_end, result_end)

                # 将最终时间格式化回字符串并更新 result
                result["starttime"] = final_start.strftime("%Y-%m-%d %H:%M:%S")
                result["endtime"] = final_end.strftime("%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError) as e:
                # 如果时间格式解析失败，则跳过此逻辑，保持 result 原样
                logger.warning(f"合并时间范围时发生格式错误: {e}")

        result = self._validate_and_correct_time(result)

        return result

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

        # 1) 节点透传的兜底号码 > extracted_info.phone > 原始问题正则兜底
        state_phone = cached_phone.strip() if isinstance(cached_phone, str) else cached_phone
        if not state_phone:
            state_phone = self._extract_phone(extracted_info)
        if not state_phone:
            state_phone = extract_first_phone(original_question) or None
        cached_phone = state_phone

        # 2) 回写 extracted_info.phone，保证任何下游再读该字段时口径一致
        if cached_phone:
            extracted_info["phone"] = [cached_phone]

        time_info = await self._parse_time_range(original_question, extracted_info, create_time)
        retrieved_map = self._build_retrieved_map(retrieved_qa)

        # --- 第一阶段：数据准备与分组 ---
        # api_to_items: 收集需要查询的 API 分组
        api_to_items: Dict[str, List[Dict]] = {}
        # index_to_api: 建立 index -> API Code 的映射（用于后续回填）
        index_to_api: Dict[int, str] = {}

        for item in qa_list:
            idx = item.get(index_key)
            if not isinstance(idx, int) or idx not in retrieved_map:
                continue
            meta = retrieved_map[idx].get("metadata", {})
            api_full_code = self._extract_full_code(meta)
            if api_full_code:
                api_to_items.setdefault(api_full_code, []).append(item)
                index_to_api[idx] = api_full_code

        # --- 第二阶段：数据汇总 ---
        cycle = ""
        if starttime := time_info.get("starttime", ""):
            # 1. 按照指定格式解析字符串为 datetime 对象
            dt = datetime.strptime(starttime, "%Y-%m-%d %H:%M:%S")
            # 2. 提取年份和月份，并拼接固定的 "01"
            cycle = f"{dt.year:04d}{dt.month:02d}01"

        if not cycle:
            now = datetime.now()
            # 构造当月1号的日期对象
            first_day_of_month = datetime(now.year, now.month, 1)
            cycle = first_day_of_month.strftime('%Y%m%d')

        # 智策参数
        zc_query_parameter = {
            "operid": user_id if user_id is not None else "",
            "servnumber": cached_phone if cached_phone is not None else "",
            "region": region_num if region_num is not None else "999",
            "starttime": time_info.get("starttime", ""),
            "endtime": time_info.get("endtime", ""),
            "time_tj": time_info.get("time_tj", ""),
            "time_jf": time_info.get("time_jf", ""),
            "prodid": extracted_info.get("prodid", ""),
            "prodname": extracted_info.get("prodname", ""),
            "errinfo": extracted_info.get("errinfo", ""),
            "inv_id": extracted_info.get("inv_id", ""),
            "cycle": cycle,
        }

        # 能开参数
        nk_query_parameter = {
            "TELNUM": cached_phone if cached_phone is not None else "",
            "CYCLE": cycle
        }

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
                # ① 余额变动接口, 查30天余额情况
                if pure_code == "YESY_ZJYEBD":
                    if not time_info.get("endtime"):
                        time_info["endtime"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    # 1. 将字符串解析为 datetime 对象
                    dt = datetime.strptime(time_info["endtime"], "%Y-%m-%d %H:%M:%S")
                    # 2. 往前推30天，并格式化回字符串，直接覆盖原字典的值
                    time_info["starttime"] = (dt - timedelta(days=30)).strftime("%Y-%m-%d 00:00:00")

                # ② 欠费不停机接口, 问题中未提及停机时间时，开始结束时间必须传空字符
                if pure_code == "YYSY_QFBTJCX":
                    time_tj = time_info.get("time_tj")
                    if len(time_tj) != 8 or not time_tj.isdigit():
                        time_info["starttime"] = ""
                        time_info["endtime"] = ""
                    else:
                        # 仅当 time_tj 非空时，才执行时间解析与格式化
                        try:
                            parsed_time = datetime.strptime(time_tj, "%Y%m%d")
                            time_info["starttime"] = parsed_time.strftime("%Y-%m-%d 00:00:00")
                            time_info["endtime"] = parsed_time.strftime("%Y-%m-%d 23:59:59")
                        except ValueError:
                            time_info["starttime"] = ""
                            time_info["endtime"] = ""

                # ③ 缴费不开机接口, 校验格式
                if pure_code == "YESY_JFBKJCX":
                    time_jf = time_info.get("time_jf")
                    if len(time_jf) == 8 and time_jf.isdigit():
                        try:
                            datetime.strptime(time_jf, "%Y%m%d")
                        except ValueError:
                            time_info["time_jf"] = ""
                            time_info["starttime"] = ""
                            time_info["endtime"] = ""
                    else:
                        time_info["time_jf"] = ""
                        time_info["starttime"] = ""
                        time_info["endtime"] = ""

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
        await self.api_client.aclose()
