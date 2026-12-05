"""甲方查询接口的参数提取与组装（B 侧）。

把原 ``InfoQueryService`` 中「号码口径统一、时间解析、账期计算、zc/nk 参数字典、
特殊 api_code 时间重整、按 metadata 分组」的逻辑集中到本模块，便于单独维护与回归。

要素来源（跨模块，见 README.md）：
- ``app/services/preprocess_query.py`` + ``app/workflow/handlers.py`` 的 preprocess_query 节点：
  产出 ``extracted_info``（product / time / phone / location / errinfo / inv_id / prodname / prodid）与 ``cached_phone``；
- 本模块在此基础上做口径统一、LLM 时间解析与参数字典组装。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from app.data_acquisition.vector_retrieval.metadata import extract_full_code
from app.infrastructure.phone import extract_first_phone


class QueryParameterBuilder:

    @staticmethod
    def extract_phone(extracted_info: Optional[Dict]) -> Optional[str]:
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

    @staticmethod
    def resolve_phone(cached_phone: Optional[str], extracted_info: Dict,
                      original_question: str) -> Tuple[Optional[str], Dict]:
        """号码口径统一：cached_phone > extracted_info.phone > 原始问题正则兜底，并回写 extracted_info。"""
        state_phone = cached_phone.strip() if isinstance(cached_phone, str) else cached_phone
        if not state_phone:
            state_phone = QueryParameterBuilder.extract_phone(extracted_info)
        if not state_phone:
            state_phone = extract_first_phone(original_question) or None
        resolved_phone = state_phone

        # 回写 extracted_info.phone，保证任何下游再读该字段时口径一致
        if resolved_phone:
            extracted_info["phone"] = [resolved_phone]

        return resolved_phone, extracted_info

    @staticmethod
    def build_retrieved_map(retrieved_qa: List[Dict]) -> Dict[int, Dict]:
        """构建 index -> retrieved_qa_item 的映射"""
        return {item["index"]: item for item in retrieved_qa}

    @staticmethod
    def collect_api_groups(qa_list: List[Dict], index_key: str,
                           retrieved_map: Dict[int, Dict]) -> Tuple[Dict[str, List[Dict]], Dict[int, str]]:
        """按匹配条目的 metadata 解析接口编码，建立 api_to_items 与 index_to_api。"""
        api_to_items: Dict[str, List[Dict]] = {}
        index_to_api: Dict[int, str] = {}

        for item in qa_list:
            idx = item.get(index_key)
            if not isinstance(idx, int) or idx not in retrieved_map:
                continue
            meta = retrieved_map[idx].get("metadata", {})
            api_full_code = extract_full_code(meta)
            if api_full_code:
                api_to_items.setdefault(api_full_code, []).append(item)
                index_to_api[idx] = api_full_code

        return api_to_items, index_to_api

    @staticmethod
    def validate_and_correct_time(time_data: Dict[str, str]) -> Dict[str, str]:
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

    async def parse_time_range(self, llm_client, original_question: str,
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
        result = await llm_client._invoke_json(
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

        result = self.validate_and_correct_time(result)

        return result

    @staticmethod
    def compute_cycle(time_info: Dict[str, str]) -> str:
        """账期：starttime 所在月 1 号（YYYYMM01）；无 starttime 时取当月 1 号。"""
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

        return cycle

    @staticmethod
    def build_zc_query_parameter(*, user_id: Optional[str], cached_phone: Optional[str],
                                 region_num: Optional[str], time_info: Dict[str, str],
                                 extracted_info: Dict, cycle: str) -> Dict[str, Any]:
        """智策参数（全量提取，供 zc 与多接口服务共用）。"""
        return {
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

    @staticmethod
    def build_nk_query_parameter(cached_phone: Optional[str], cycle: str) -> Dict[str, Any]:
        """能开参数：当前两个业务都只需要 TELNUM / CYCLE，具体业务内部再自行裁剪与补充。"""
        return {
            "TELNUM": cached_phone if cached_phone is not None else "",
            "CYCLE": cycle
        }

    @staticmethod
    def adjust_time_for_api_code(pure_code: str, time_info: Dict[str, Any]) -> Dict[str, Any]:
        """针对特殊 zc 接口的时间参数重整（原地修改并返回 time_info）。"""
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

        return time_info
