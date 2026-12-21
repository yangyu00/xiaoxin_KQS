from typing import List, Dict, Any, Optional
from langgraph.config import get_stream_writer

from app.core.stream_events import emit, emit_processing
from app.domain.names import NodeName


class RedirectionService:

    async def redirection(
            self,
            redirection_uri: str,
            matched_qa_list: List[Dict[str, Any]],
            session_id: str,
            cached_phone: Optional[str],
    ) -> str:
        # 获取流写入器
        writer = get_stream_writer()

        first_match = matched_qa_list[0]
        access_key = first_match.get("access_key")

        emit(writer, {"type": "redirection", "access_key": access_key,
                      "cached_phone": cached_phone,
                      "redirection_uri": redirection_uri,
                      "session_id": session_id})
        emit_processing(
            writer,
            "messages",
            NodeName.REDIRECTION,
            f"知识ID: {access_key}, 缓存电话：{cached_phone}",
        )

        return access_key
