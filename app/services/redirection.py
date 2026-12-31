from typing import Any

from langgraph.config import get_stream_writer

from app.core.stream_events import emit, emit_processing, service_redirection_event
from app.core.tracing import request_id
from app.domain.names import NodeName


class RedirectionService:

    async def redirection(
            self,
            redirection_uri: str,
            matched_qa_list: list[dict[str, Any]],
            session_id: str,
            cached_phone: str | None,
    ) -> str:
        # 获取流写入器
        writer = get_stream_writer()

        first_match = matched_qa_list[0] if matched_qa_list else {}
        access_key = first_match.get("access_key", "")

        emit(writer, service_redirection_event(
            access_key, cached_phone, redirection_uri, session_id
        ))
        # 与其余 messages 事件保持同一形状：带上本次请求的 request_id。
        emit_processing(
            writer,
            "messages",
            NodeName.REDIRECTION,
            f"知识ID: {access_key}, 缓存电话：{cached_phone}",
            rid=request_id(),
        )

        return access_key
