import httpx
import json
from typing import Optional, List, Dict, Any
from langgraph.config import get_stream_writer
from loguru import logger

from app.core.settings import settings


class MultiAPIService:
    _http_client = None
    # 配置常量
    BASE_URL = settings.MULTIAPI_SERVICE_URL

    def __init__(self):
        if MultiAPIService._http_client is None:
            MultiAPIService._http_client = httpx.AsyncClient(timeout=300.0)

    async def generate_answer(
            self,
            session_id: str,
            original_question: str,
            additional_info: str,
            matched_qa_list: List[Dict[str, Any]],
            region_num: Optional[str],
            zc_query_parameter: Dict[str, Any],
            nk_query_parameter: Dict[str, Any],
            cached_phone: Optional[str],
    ) -> tuple[str, bool, str]:
        """
        调用外部多接口服务并流式返回结果。
        """
        access_key = str(matched_qa_list[0].get("access_key"))
        needs_redirection = False
        redirection_uri = ""

        payload = {
            "access_key": access_key,
            "session_id": session_id,
            "region_num": region_num,
            "user_query": original_question,
            "additional_info": additional_info,
            "zc_query_parameter": zc_query_parameter,
            "nk_query_parameter": nk_query_parameter,
        }

        #########################################
        writer = get_stream_writer()
        processing_event = {
            "type": "messages",
            "current_node": "multi_api",
            "node_state": "processing",
            "output": f"知识ID: {access_key}, 查询接口: 多接口, 缓存电话：{cached_phone}"
        }
        writer(processing_event)
        #########################################

        full_response = ""

        try:
            # 2. 复用已创建的客户端，发起流式请求
            logger.info(payload)
            async with MultiAPIService._http_client.stream(
                    "POST",
                    self.BASE_URL,
                    json=payload
            ) as response:
                if response.status_code != 200:
                    error_msg = f"调用多接口服务失败，状态码: {response.status_code}"
                    self._emit_stream_event("answer_chunk", error_msg, writer)
                    return error_msg, needs_redirection, ""

                # 3. 逐块读取并转发
                tool_duration = 0.0
                send_formTable = False
                formTable_data = {}
                async for chunk in response.aiter_text():
                    if chunk.strip():
                        json_data = self._parse_sse_chunk(chunk)
                        if isinstance(json_data, str) and json_data:
                            content = ""
                            full_response += json_data
                            self._emit_stream_event("answer_chunk", content, writer)
                            continue

                        if isinstance(json_data, dict):
                            if json_data.get("type", "") == "messages" and "content" in json_data:
                                content = json_data["content"]
                                full_response += content
                                self._emit_stream_event("answer_chunk", content, writer)

                            if json_data.get("type", "") == "warning" and "content" in json_data:
                                content = json_data["content"]
                                self._emit_stream_event("answer_chunk", content, writer)

                            if json_data.get("type", "") == "tool_monitor":
                                tool_duration = tool_duration + (float(json_data.get("duration_ms", 0.0)) / 1000)
                                self._emit_stream_event("logs", json_data, writer)

                            if json_data.get("type", "") == "formTable":
                                send_formTable = True
                                formTable_data = json_data

                            if json_data.get("type", "") == "redirection":
                                redirection_uri_set = {"账单", "流量", "家庭宽带", "余额溯源"}
                                redirection_uri = json_data.get("input_args", {}).get("agent_name", "")
                                for i in redirection_uri_set:
                                    if i in redirection_uri:
                                        redirection_uri = i
                                        break

                                if redirection_uri:
                                    needs_redirection = True

                                self._emit_stream_event("logs", json_data, writer)
                                break

                # self._emit_stream_event("answer_chunk", f"\n多接口agent工具调用总时间：{tool_duration:.2f} 秒", writer)
                if send_formTable:
                    writer(formTable_data)

        except Exception as e:
            error_msg = f"连接多接口服务时发生异常: {str(e)}"
            self._emit_stream_event("answer_chunk", error_msg, writer)
            return error_msg, needs_redirection, ""

        return full_response, needs_redirection, redirection_uri

    def _parse_sse_chunk(self, chunk: str) -> dict | str:
        """解析 SSE 数据块，去除 data: 前缀并提取内容"""
        json_data = chunk
        if json_data.startswith("data:"):
            json_data = json_data[5:].strip()
            if "[DONE]" in json_data:
                return ""
            try:
                json_data = json.loads(json_data)
            except json.JSONDecodeError:
                json_data = f"JSON解析失败，原始数据为: {json_data}"

        return json_data

    @staticmethod
    def _emit_stream_event(event_type: str, content: str | dict, writer=None):
        if writer is None:
            try:
                writer = get_stream_writer()
            except Exception:
                return

        event = {
            "type": event_type,
            "current_node": "multi_api",
            "content": content
        }
        writer(event)
