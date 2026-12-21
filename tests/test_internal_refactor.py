"""纯内部改造回归：状态显式写回、策略对象唯一、共享工具、失败值不缓存。

这些测试只验证「内部怎么组织」，不涉及 HTTP / SSE / 外部上游契约。
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import app.data_acquisition.party_interfaces.api_code_extend as ext_mod
import app.data_acquisition.vector_retrieval.retrieved_add as ra_mod
import app.workflow.handlers as handlers
from app.agents._json import maybe_json
from app.agents.dispatch import _maybe_json as dispatch_maybe_json
from app.agents.middleware import _maybe_json as middleware_maybe_json
from app.core.context import AppContext
from app.core.settings import Settings
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService
from app.infrastructure.llm.config import LLMCallConfig
from app.resources.spec_ids import SPEC_IDS
from app.services.rule_match import SPEC_IDS as RULE_SPEC_IDS

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "x",
    "INT_LLM_MODEL_NAME": "m",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "x",
    "ANS_LLM_MODEL_NAME": "m",
    "EXEC_LLM_BASE_URL": "http://localhost:1/v1",
    "EXEC_LLM_API_KEY": "x",
    "EXEC_LLM_MODEL_NAME": "exec-model",
    "MINIO_HOST": "134.84.27.98",
    "MINIO_ACCESS_KEY": "x",
    "MINIO_SECRET_KEY": "x",
    "GBASE_USER": "x",
    "GBASE_PASSWORD": "x",
    "RUN_MODE": "PROD",
}


def _qa(index: int, access_key: str) -> dict:
    return {
        "index": index,
        "access_key": access_key,
        "question": "q",
        "answer": "a",
        "metadata": {},
    }


class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return {"data": self._data}


class _Client:
    def __init__(self, data):
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, *args, **kwargs):
        return _Resp(self.data)


def test_add_retrieved_returns_new_list_without_mutating_input():
    service = RetrievedAddService()
    base = [_qa(1, "id-1")]

    async def _keywords(*, reasons=None, session=None):
        return ["停机"]

    async def _ids(keyword, *, reasons=None, session=None):
        return ["id-1", "id-2"]

    data = [
        {"id": "id-1", "text": "重复", "metadata": {"content": "a1"}},
        {"id": "id-2", "text": "补回", "metadata": {"content": "a2"}},
    ]
    with patch.object(ra_mod, "get_keywords", _keywords), \
            patch.object(ra_mod, "get_ids", _ids), \
            patch.object(ra_mod.httpx, "AsyncClient", lambda *a, **k: _Client(data)):
        got, _ = asyncio.run(service.add_retrieved_with_reasons("我要停机", base))

    assert len(base) == 1  # 入参未被原地 append
    assert got is not base
    assert len(got) == 2 and got[1]["access_key"] == "id-2"


def test_candidate_select_patch_carries_enriched_retrieved_qa():
    enriched = [_qa(1, "id-1"), _qa(2, "id-2")]

    class _RetrievedAdd:
        async def add_retrieved_with_reasons(self, *, user_query, retrieved_qa):
            return enriched, []

    class _RuleMatch:
        async def rule_match_with_reasons(self, *, user_query, retrieved_qa):
            return retrieved_qa, []

    class _Selection:
        async def del_candidates(self, question, qa_list):
            return qa_list, []

        async def select_candidates_with_reasons(self, *args):
            return [{"candidate_index": 1}], []

    class _Ctx:
        retrieved_add = _RetrievedAdd()
        rule_match = _RuleMatch()
        candidate_selection = _Selection()

    state = {
        "original_question": "q",
        "cleaned_question": "q",
        "minimal_question": "q",
    }
    with patch.object(handlers, "get_stream_writer", return_value=lambda e: None):
        result = asyncio.run(handlers.candidate_select(state, _Ctx()))

    assert result["retrieved_qa"] is enriched
    assert result["candidate_qa"] == [{"candidate_index": 1}]


def test_llm_call_config_is_the_single_strategy_object():
    cfg = Settings(FULL_ENV)
    call = cfg.LLM_CALL
    assert isinstance(call, LLMCallConfig)
    assert call.rate_limit_max_wait == 60.0

    ctx = AppContext(cfg)
    assert ctx.intention_llm._cfg is call
    assert ctx.answer_llm._cfg is call
    assert ctx.exec_llm._cfg is call


def test_maybe_json_is_shared_and_spec_ids_are_centralized():
    assert dispatch_maybe_json is maybe_json
    assert middleware_maybe_json is maybe_json
    assert RULE_SPEC_IDS is SPEC_IDS


def test_api_code_extend_empty_response_is_not_cached():
    ext_mod.clear_cache()
    calls = []

    async def _empty(option_key, client, url):
        calls.append(option_key)
        return ""

    with patch.object(ext_mod, "_fetch", _empty):
        first = asyncio.run(ext_mod.get_api_code_extend("K"))
        second = asyncio.run(ext_mod.get_api_code_extend("K"))

    assert first == second == ""
    assert len(calls) == 2  # 第二次未命中缓存，重新取上游
    assert not any(key.endswith("|K") for key in ext_mod._cache)
    ext_mod.clear_cache()
