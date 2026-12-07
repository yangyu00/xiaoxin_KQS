"""LLM 客户端测试：失败日志、重试策略、异常分类与流式收敛，不连接任何外部服务。"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.infrastructure.llm import LLMCallConfig, LLMService
from app.infrastructure.llm import client as client_mod
from app.infrastructure.llm.errors import is_retryable
from app.services import answer_generation as ag_mod
from app.services.answer_generation import AnswerGenerationService

SYSTEM_PROMPT = "系统提示-唯一标识-SYS"
USER_INPUT = "用户输入-唯一标识-USR"
API_KEY = "SECRET-KEY-不应写入日志"
BASE_URL = "http://llm.example/v1"

# 失败日志相关用例关掉两层重试，保持「一次调用失败即记录」的原有语义；
# 传输层与内容层重试分别由专门用例覆盖。
NO_RETRY = LLMCallConfig(max_retries=0, content_retries=0)


class CapturingLogger:
    """替身 logger：记录 error / exception 消息与传入的异常对象。"""

    def __init__(self):
        self.records: list[tuple[str, object | None]] = []
        self.warnings: list[str] = []
        self._pending_exc = None

    def opt(self, *, exception=None, **kwargs):
        self._pending_exc = exception
        return self

    def error(self, message, *args, **kwargs):
        self.records.append((message, self._pending_exc))
        self._pending_exc = None

    def warning(self, message, *args, **kwargs):
        self.warnings.append(str(message))

    def exception(self, message, *args, **kwargs):
        self.records.append((message, None))
        self._pending_exc = None

    def info(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass


class FakeResponse:
    def __init__(self, content: str):
        self.content = content


class FakeLLM:
    """按 excs 顺序抛异常，耗尽后返回 content；calls 记录实际发起次数。"""

    def __init__(self, content: str = "", exc: BaseException | None = None, excs=None):
        self.content = content
        self.excs = list(excs) if excs is not None else ([exc] if exc else [])
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append(messages)
        if self.excs:
            raise self.excs.pop(0)
        return FakeResponse(self.content)


class FakeChunk:
    def __init__(self, content: str):
        self.content = content


class FakeStreamLLM:
    """先产出一段内容再断流，用于验证「已推送内容后不重试」。"""

    def __init__(self, exc: BaseException):
        self.exc = exc
        self.attempts = 0

    async def astream(self, messages):
        self.attempts += 1
        yield FakeChunk("部分回答-唯一标识-PART")
        raise self.exc


class FakeFirstChunkFailLLM:
    """首包前失败一次，第二次正常，用于验证首包前可重试。"""

    def __init__(self, exc: BaseException):
        self.exc = exc
        self.attempts = 0

    async def astream(self, messages):
        self.attempts += 1
        if self.attempts == 1:
            raise self.exc
        yield FakeChunk("重试后恢复-唯一标识-OK")


def _make_service(fake_llm, config: LLMCallConfig | None = None) -> LLMService:
    with patch.object(client_mod, "ChatOpenAI", return_value=fake_llm):
        return LLMService(
            base_url=BASE_URL,
            model="intent-model",
            api_key=API_KEY,
            temperature=0.1,
            config=config or NO_RETRY,
        )


def _run(coro):
    return asyncio.run(coro)


# ---- 失败日志（行为与改造前一致）----


def test_normal_json_has_no_error_log():
    svc = _make_service(FakeLLM(content='{"retain": 1}'))
    cap = CapturingLogger()
    with patch.object(client_mod, "logger", cap):
        result = _run(svc.invoke_json(SYSTEM_PROMPT, USER_INPUT))
    assert result == {"retain": 1}
    assert cap.records == []


def test_invoke_exception_logs_full_context_and_reraises():
    exc = RuntimeError("upstream 500")
    svc = _make_service(FakeLLM(exc=exc))
    cap = CapturingLogger()
    with patch.object(client_mod, "logger", cap), pytest.raises(RuntimeError):
        _run(svc.invoke_json(SYSTEM_PROMPT, USER_INPUT))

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
    with patch.object(client_mod, "logger", cap):
        result = _run(svc.invoke_json(SYSTEM_PROMPT, USER_INPUT, fallback=fallback))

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
    with patch.object(client_mod, "logger", cap), pytest.raises(TimeoutError):
        _run(svc.invoke_text(SYSTEM_PROMPT, USER_INPUT))

    message, logged_exc = cap.records[0]
    assert SYSTEM_PROMPT in message and USER_INPUT in message
    assert "invoke_text" in message and "read timeout" in message
    assert logged_exc is exc
    assert API_KEY not in message


def test_invoke_text_empty_response_logs_error():
    svc = _make_service(FakeLLM(content="   "))
    cap = CapturingLogger()
    with patch.object(client_mod, "logger", cap):
        result = _run(svc.invoke_text(SYSTEM_PROMPT, USER_INPUT))
    assert result == ""
    assert len(cap.records) == 1
    assert "返回内容为空" in cap.records[0][0]


def test_markdown_fenced_json_is_parsed():
    svc = _make_service(FakeLLM(content='```json\n{"j": 1}\n```'))
    assert _run(svc.invoke_json(SYSTEM_PROMPT, USER_INPUT)) == {"j": 1}


# ---- 重试策略（P0）----


def test_retryable_exception_retried_then_succeeds():
    fake = FakeLLM(
        content='{"retain": 1}',
        excs=[httpx.ReadTimeout("timeout-1"), httpx.ReadTimeout("timeout-2")],
    )
    svc = _make_service(fake, config=LLMCallConfig(max_retries=2))
    cap = CapturingLogger()
    with patch.object(client_mod, "logger", cap), \
            patch.object(client_mod.asyncio, "sleep", new=AsyncMock()) as sleep:
        result = _run(svc.invoke_json(SYSTEM_PROMPT, USER_INPUT))

    assert result == {"retain": 1}
    assert len(fake.calls) == 3
    assert len(cap.warnings) == 2
    assert cap.records == []
    assert sleep.await_count == 2


def test_non_retryable_exception_skips_retry():
    """未分类异常（代码缺陷类）不重试，避免把 bug 放大成多次调用。"""
    fake = FakeLLM(exc=ValueError("bad prompt"))
    svc = _make_service(fake, config=LLMCallConfig(max_retries=3))
    cap = CapturingLogger()
    with patch.object(client_mod, "logger", cap), \
            patch.object(client_mod.asyncio, "sleep", new=AsyncMock()) as sleep, \
            pytest.raises(ValueError):
        _run(svc.invoke_json(SYSTEM_PROMPT, USER_INPUT))

    assert len(fake.calls) == 1
    assert cap.warnings == []
    assert len(cap.records) == 1
    assert sleep.await_count == 0


def test_retry_exhausted_logs_context_and_reraises():
    excs = [TimeoutError("t1"), TimeoutError("t2"), TimeoutError("t3")]
    fake = FakeLLM(excs=excs)
    svc = _make_service(fake, config=LLMCallConfig(max_retries=2))
    cap = CapturingLogger()
    with patch.object(client_mod, "logger", cap), \
            patch.object(client_mod.asyncio, "sleep", new=AsyncMock()), \
            pytest.raises(TimeoutError):
        _run(svc.invoke_text(SYSTEM_PROMPT, USER_INPUT))

    assert len(fake.calls) == 3
    assert len(cap.warnings) == 2
    assert len(cap.records) == 1
    message, logged_exc = cap.records[0]
    assert "尝试=3/3" in message
    assert SYSTEM_PROMPT in message and USER_INPUT in message
    assert API_KEY not in message
    assert logged_exc is excs[-1]


def test_exception_classification():
    assert is_retryable(TimeoutError()) is True
    assert is_retryable(ConnectionError()) is True
    assert is_retryable(httpx.ReadTimeout("x")) is True
    assert is_retryable(httpx.ConnectError("x")) is True
    assert is_retryable(ValueError("x")) is False
    assert is_retryable(RuntimeError("x")) is False


# ---- 流式（收敛到统一客户端）----


def test_stream_failure_after_partial_content_is_not_retried():
    exc = ConnectionError("stream closed")
    fake_stream = FakeStreamLLM(exc)
    with patch.object(client_mod, "ChatOpenAI", return_value=fake_stream):
        client = LLMService(
            base_url=BASE_URL, model="ans-model", api_key=API_KEY,
            config=LLMCallConfig(max_retries=2),
        )
    svc = AnswerGenerationService(client)
    cap = CapturingLogger()
    emitted = []
    with patch.object(client_mod, "logger", cap), \
            patch.object(ag_mod, "get_stream_writer", return_value=emitted.append), \
            patch.object(client_mod.asyncio, "sleep", new=AsyncMock()) as sleep, \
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
    # 已推送内容后断流不重试，否则前端会收到重复答案
    assert fake_stream.attempts == 1
    assert sleep.await_count == 0


def test_stream_first_chunk_failure_is_retried_before_emitting():
    fake_stream = FakeFirstChunkFailLLM(httpx.ConnectError("connect failed"))
    with patch.object(client_mod, "ChatOpenAI", return_value=fake_stream):
        client = LLMService(
            base_url=BASE_URL, model="ans-model", api_key=API_KEY,
            config=LLMCallConfig(max_retries=1),
        )
    cap = CapturingLogger()

    async def collect():
        return [c async for c in client.invoke_stream(SYSTEM_PROMPT, USER_INPUT)]

    with patch.object(client_mod, "logger", cap), \
            patch.object(client_mod.asyncio, "sleep", new=AsyncMock()) as sleep:
        chunks = _run(collect())

    assert chunks == ["重试后恢复-唯一标识-OK"]
    assert fake_stream.attempts == 2
    assert len(cap.warnings) == 1
    assert cap.records == []
    assert sleep.await_count == 1
