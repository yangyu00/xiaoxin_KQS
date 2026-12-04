import httpx
import json
import uuid
from typing import Optional, List, Dict, Any
from langgraph.config import get_stream_writer
from loguru import logger

from app.core.settings import settings


class TroubleshootService:
    _http_client = None
    # 配置常量
    BASE_URL = settings.TROUBLESHOOT_SERVICE_URL

    def __init__(self):
        if TroubleshootService._http_client is None:
            TroubleshootService._http_client = httpx.AsyncClient(timeout=300.0)

    async def generate_answer(
            self,
            original_question: str,
            matched_qa_list: List[Dict[str, Any]],
            region_num: Optional[str],
            cached_phone: Optional[str]
    ) -> tuple[str, str]:
        """
        调用外部排障服务并流式返回结果。
        """

        if not matched_qa_list:
            troubleshoot_id = "901"
        else:
            troubleshoot_id = str(matched_qa_list[0].get("matched_index"))

        session_id = str(uuid.uuid4())
        payload = {
            "session_id": session_id,
            "region_num": region_num,
            "user_query": original_question,
            "troubleshoot_id": troubleshoot_id
        }

        #########################################
        writer = get_stream_writer()
        processing_event = {
            "type": "messages",
            "current_node": "multi_api",
            "node_state": "processing",
            "output": f"知识ID: {troubleshoot_id}, 缓存电话：{cached_phone}"
        }
        writer(processing_event)
        #########################################

        full_response = ""

        try:
            # 2. 复用已创建的客户端，发起流式请求
            logger.info(payload)
            async with TroubleshootService._http_client.stream(
                    "POST",
                    self.BASE_URL,
                    json=payload
            ) as response:
                if response.status_code != 200:
                    error_msg = f"调用排障服务失败，状态码: {response.status_code}"
                    self._emit_stream_event("answer_chunk", error_msg, writer)
                    return error_msg, ""

                # 3. 逐块读取并转发
                async for chunk in response.aiter_text():
                    if chunk.strip():
                        content = self._parse_sse_chunk(chunk)
                        full_response += content
                        self._emit_stream_event("answer_chunk", content, writer)

        except Exception as e:
            error_msg = f"连接排障服务时发生异常: {str(e)}"
            self._emit_stream_event("answer_chunk", error_msg, writer)
            return error_msg, ""

        return full_response, ""

    def _parse_sse_chunk(self, chunk: str) -> str:
        """解析 SSE 数据块，去除 data: 前缀并提取内容"""
        content = chunk
        if content.startswith("data:"):
            content = content[5:].strip()
            try:
                json_data = json.loads(content)
                if "content" in json_data:
                    content = json_data["content"]
            except json.JSONDecodeError:
                pass
        if content == "[DONE]":
            return ""

        return content

    @staticmethod
    def _emit_stream_event(event_type: str, content: str, writer=None):
        if writer is None:
            try:
                writer = get_stream_writer()
            except Exception:
                return

        event = {
            "type": event_type,
            "current_node": "troubleshoot",
            "content": content
        }
        writer(event)
