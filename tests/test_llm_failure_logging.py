"""LLM 无法正常返回时的详细错误日志测试：不连接任何外部服务。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services import answer_generation as ag_mod
from app.services import base_llm as bl_mod
from app.services.answer_generation import AnswerGenerationService
from app.services.base_llm import BaseLLMService

SYSTEM_PROMPT = "系统提示-唯一标识-SYS"
USER_INPUT = "用户输入-唯一标识-USR"
API_KEY = "SECRET-KEY-不应写入日志"
BASE_URL = "http://llm.example/v1"


class CapturingLogger:
    """替身 logger：记录 error / exception 消息与传入的异常对象。"""

    def __init__(self):
        self.records: list[tuple[str, object | None]] = []
        self._pending_exc = None

    def opt(self, *, exception=None, **kwargs):
        self._pending_exc = exception
        return self

    def error(self, message, *args, **kwargs):
        self.records.append((message, self._pending_exc))
        self._pending_exc = None

    def exception(self, message, *args, **kwargs):
        self.records.append((message, None))
        self._pending_exc = None

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass


class FakeResponse:
    def __init__(self, content: str):
        self.content = content


class FakeLLM:
    def __init__(self, content: str = "", exc: BaseException | None = None):
        self.content = content
        self.exc = exc
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if self.exc is not None:
            raise self.exc
        return FakeResponse(self.content)


class FakeChunk:
    def __init__(self, content: str):
        self.content = content


class FakeStreamLLM:
    def __init__(self, exc: BaseException):
        self.exc = exc

    async def astream(self, messages):
        yield FakeChunk("部分回答-唯一标识-PART")
        raise self.exc


def _make_service(fake_llm: FakeLLM) -> BaseLLMService:
    with patch.object(bl_mod, "ChatOpenAI", return_value=fake_llm):
        return BaseLLMService(
            base_url=BASE_URL, model="intent-model",
            api_key=API_KEY, temperature=0.1,
        )


def _run(coro):
    return asyncio.run(coro)


def test_normal_json_has_no_error_log():
    svc = _make_service(FakeLLM(content='{"retain": 1}'))
    cap = CapturingLogger()
    with patch.object(bl_mod, "logger", cap):
        result = _run(svc._invoke_json(SYSTEM_PROMPT, USER_INPUT))
    assert result == {"retain": 1}
    assert cap.records == []


def test_invoke_exception_logs_full_context_and_reraises():
    exc = RuntimeError("upstream 500")
    svc = _make_service(FakeLLM(exc=exc))
    cap = CapturingLogger()
    with patch.object(bl_mod, "logger", cap), pytest.raises(RuntimeError):
        _run(svc._invoke_json(SYSTEM_PROMPT, USER_INPUT))

    assert len(cap.records) == 1
    message, logged_exc = cap.records[0]
    for fragment in (SYSTEM_PROMPT, USER_INPUT, BASE_URL, "intent-model",
                     "模型调用异常", "RuntimeError", "upstream 500"):
        assert fragment in message
    assert API_KEY not in message
    assert logged_exc is exc


def test_invalid_json_logs_raw_content_and_returns_fallback():
    svc = _make_service(FakeLLM(content="这不是 JSON"))
    cap = CapturingLogger()
    fallback = {"decision": "ambiguous"}
    with patch.object(bl_mod, "logger", cap):
        result = _run(svc._invoke_json(SYSTEM_PROMPT, USER_INPUT, fallback=fallback))

    assert result == fallback
    assert len(cap.records) == 1
    message, _ = cap.records[0]
    for fragment in (SYSTEM_PROMPT, USER_INPUT, "这不是 JSON",
                     "返回内容不是合法 JSON", "JSONDecodeError"):
        assert fragment in message
    assert API_KEY not in message


def test_invoke_text_exception_logs_and_reraises():
    exc = TimeoutError("read timeout")
    svc = _make_service(FakeLLM(exc=exc))
    cap = CapturingLogger()
    with patch.object(bl_mod, "logger", cap), pytest.raises(TimeoutError):
        _run(svc._invoke_text(SYSTEM_PROMPT, USER_INPUT))

    message, logged_exc = cap.records[0]
    assert SYSTEM_PROMPT in message and USER_INPUT in message
    assert "invoke_text" in message and "read timeout" in message
    assert logged_exc is exc
    assert API_KEY not in message


def test_invoke_text_empty_response_logs_error():
    svc = _make_service(FakeLLM(content="   "))
    cap = CapturingLogger()
    with patch.object(bl_mod, "logger", cap):
        result = _run(svc._invoke_text(SYSTEM_PROMPT, USER_INPUT))
    assert result == ""
    assert len(cap.records) == 1
    assert "返回内容为空" in cap.records[0][0]


def test_stream_failure_logs_full_context_and_reraises():
    exc = ConnectionError("stream closed")
    client = SimpleNamespace(
        llm=FakeStreamLLM(exc),
        _model="ans-model",
        _base_url=BASE_URL,
    )
    svc = AnswerGenerationService(client)
    cap = CapturingLogger()
    emitted = []
    with patch.object(ag_mod, "logger", cap), \
            patch.object(ag_mod, "get_stream_writer", return_value=emitted.append), \
            pytest.raises(ConnectionError):
        _run(svc.generate_final_response_streaming(
            question="用户问题-唯一标识-Q",
            additional_info=None,
            logic_template="SOP-唯一标识-SOP",
            ref_info={"余额-唯一标识": 100},
            attachment_exists=False,
        ))

    assert len(cap.records) == 1
    message, logged_exc = cap.records[0]
    for fragment in ("用户问题-唯一标识-Q", "SOP-唯一标识-SOP", "余额-唯一标识",
                     "部分回答-唯一标识-PART", "ans-model", BASE_URL,
                     "astream", "ConnectionError", "stream closed"):
        assert fragment in message
    assert API_KEY not in message
    assert logged_exc is exc
    assert any(isinstance(e, dict) and e.get("type") == "answer_chunk" for e in emitted)
