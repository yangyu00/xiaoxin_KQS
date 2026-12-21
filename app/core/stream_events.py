"""custom stream 事件的唯一形状构造与发射入口。

普通分支（answer_generation / redirection / candidate_select / get_similar_qa）
与 agent 分支（multi_api / ExecutorMiddleware / tools）的形状构造收在一处，
各调用点仍传入自己的 ``get_stream_writer()``，因此：

- 事件字典的键与插入顺序逐字不变（routes.py 用 ``json.dumps`` 按插入序输出）；
- 测试对模块级 ``get_stream_writer`` 的 patch 生效；
- 不新增事件类型、不改 current_node、不碰 NodeSpec.emit 白名单。

``emitter`` 是 ``get_stream_writer()`` 返回的可调用对象，由调用方传入，
本模块不自行取流写入器，避免与 LangGraph 的运行上下文解绑。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

Emitter = Callable[[dict[str, Any]], None]


def emit(emitter: Emitter, event: dict[str, Any]) -> None:
    """把一个已构造好的事件交给调用方的流写入器。"""
    emitter(event)


def processing_event(
    event_type: str,
    current_node: str,
    output: Any,
    *,
    rid: str | None = None,
) -> dict[str, Any]:
    """构造处理中事件；rid 为 None 时不带 request_id 字段。"""
    event: dict[str, Any] = {
        "type": event_type,
        "current_node": current_node,
        "node_state": "processing",
        "output": output,
    }
    if rid is not None:
        event["request_id"] = rid
    return event


def emit_processing(
    emitter: Emitter,
    event_type: str,
    current_node: str,
    output: Any,
    *,
    rid: str | None = None,
) -> None:
    emit(emitter, processing_event(event_type, current_node, output, rid=rid))


# ---- 命中信息：知识ID / 查询接口 / 缓存电话 ----

NO_API_CODE = "未调用接口"
NO_CACHED_PHONE = "无缓存电话"
MULTI_API_INTERFACE = "多接口"


def match_info_text(
    access_key: Any,
    api_code: Any,
    cached_phone: Any,
    *,
    api_code_extend: str = "",
) -> str:
    """构造前端 messages 事件的三项命中信息，单接口 / 多接口共用一份口径。

    ``api_code_extend`` 只给单接口分支的扩展说明用；为空时不留多余空格，
    多接口分支直接传 ``MULTI_API_INTERFACE``，不查询、也不拼接扩展说明。
    """
    interface = str(api_code) if api_code else NO_API_CODE
    if api_code_extend:
        interface = f"{interface} {api_code_extend}"
    phone = str(cached_phone) if cached_phone else NO_CACHED_PHONE
    knowledge_id = access_key if access_key is not None else ""
    return f"知识ID: {knowledge_id}, 查询接口: {interface}, 缓存电话：{phone}"


def emit_match_info(
    emitter: Emitter,
    current_node: str,
    *,
    access_key: Any,
    api_code: Any,
    cached_phone: Any,
    api_code_extend: str = "",
    rid: str | None = None,
) -> None:
    """在最终 answer_chunk 之前发一条 messages 命中信息事件。"""
    emit_processing(
        emitter,
        "messages",
        current_node,
        match_info_text(access_key, api_code, cached_phone, api_code_extend=api_code_extend),
        rid=rid,
    )


# ---- /ask 冻结事件形状的集中构造 ----


def answer_chunk_event(current_node: str, content: Any, *, rid: str | None = None) -> dict:
    event: dict[str, Any] = {
        "type": "answer_chunk",
        "current_node": current_node,
        "content": content,
    }
    if rid is not None:
        event["request_id"] = rid
    return event


def logs_content_event(current_node: str, content: Any, *, rid: str | None = None) -> dict:
    event: dict[str, Any] = {
        "type": "logs",
        "current_node": current_node,
        "content": content,
    }
    if rid is not None:
        event["request_id"] = rid
    return event


def tool_monitor_event(
    tool_name: str, input_args: Any, duration_ms: float, response_data: Any
) -> dict:
    return {
        "type": "tool_monitor",
        "tool_name": tool_name,
        "input_args": input_args,
        "duration_ms": duration_ms,
        "response_data": response_data,
    }


def form_table_event(answer_type: int, content: Any) -> dict:
    return {"type": "formTable", "answerType": answer_type, "content": content}


def warning_event(content: Any) -> dict:
    return {"type": "warning", "content": content}


def tool_redirection_event(tool_name: str, input_args: Any) -> dict:
    """中间件拦截 invoke_agent 时发出的 redirection 事件（tool 侧形状）。"""
    return {"type": "redirection", "tool_name": tool_name, "input_args": input_args}


def service_redirection_event(
    access_key: Any, cached_phone: Any, redirection_uri: Any, session_id: Any
) -> dict:
    """RedirectionService 发出的 redirection 事件（service 侧形状，字段不同）。"""
    return {
        "type": "redirection",
        "access_key": access_key,
        "cached_phone": cached_phone,
        "redirection_uri": redirection_uri,
        "session_id": session_id,
    }


def get_similar_qa_event(search_results: Any) -> dict:
    return {"type": "get_similar_qa", "search_results": search_results}


def attachment_judge_event(access_key: Any, show_attachment: Any) -> dict:
    return {
        "type": "attachment_judge",
        "access_key": access_key,
        "show_attachment": show_attachment,
    }
