"""回归测试：P0 补回的召回 / 择优 / 相似QA 原因均由节点层输出。"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import app.data_acquisition.vector_retrieval.retrieved_add as ra_mod
import app.data_acquisition.vector_retrieval.keywords_client as kc_mod
import app.services.candidate_selection as cs_mod
import app.services.get_similar_qa as gs_mod
import app.workflow.handlers as handlers
from app.data_acquisition.vector_retrieval.retrieved_add import RetrievedAddService
from app.services.candidate_selection import CandidateSelectionService
from app.services.get_similar_qa import GetSimilarQAService


def _qa(index, question="q", answer="a", metadata=None, access_key=None):
    return {
        "index": index,
        "access_key": access_key or f"ak-{index}",
        "question": question,
        "answer": answer,
        "metadata": metadata or {},
    }


class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return {"data": self._data}


class _Client:
    def __init__(self, data=None, exc=None):
        self.data = data or []
        self.exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, *args, **kwargs):
        if self.exc:
            raise self.exc
        return _Resp(self.data)


# ---------- 一、关键词 / 知识 ID 补回召回 ----------

def test_add_retrieved_keywords_empty_and_no_hit():
    service = RetrievedAddService()
    base = [_qa(1)]

    async def _empty(*, reasons=None, session=None):
        return []

    with patch.object(ra_mod, "get_keywords", _empty):
        got, reasons = asyncio.run(
            service.add_retrieved_with_reasons("停机", list(base))
        )
    assert got == base
    assert reasons == ["关键词召回：关键词表为空，未补充候选"]

    async def _keywords(*, reasons=None, session=None):
        return ["停机", "宽带"]

    with patch.object(ra_mod, "get_keywords", _keywords):
        got, reasons = asyncio.run(
            service.add_retrieved_with_reasons("查流量", list(base))
        )
    assert got == base
    assert any("未命中关键词表中的任一关键词" in r for r in reasons)

    # 旧签名仍返回列表
    with patch.object(ra_mod, "get_keywords", _empty):
        legacy = asyncio.run(service.add_retrieved("停机", list(base)))
    assert legacy == base


def test_add_retrieved_full_path_records_hits_ids_dedup_and_added():
    service = RetrievedAddService()
    base = [_qa(1, "已有", access_key="id-1")]

    async def _keywords(*, reasons=None, session=None):
        return ["停机", "宽带", "国际漫游"]

    async def _ids(keyword, *, reasons=None, session=None):
        mapping = {"停机": ["id-1", "id-2"], "宽带": ["id-3"], "国际漫游": []}
        if not mapping[keyword] and reasons is not None:
            reasons.append(f"关键词召回：关键词「{keyword}」未查到知识ID")
        return mapping[keyword]

    data = [
        {"id": "id-1", "text": "重复条目", "metadata": {"content": "a1"}},
        {"id": "id-2", "text": "补回条目2", "metadata": {"content": "a2"}},
        {"id": "id-3", "text": "补回条目3", "metadata": {"content": "a3"}},
    ]
    with patch.object(ra_mod, "get_keywords", _keywords), \
            patch.object(ra_mod, "get_ids", _ids), \
            patch.object(ra_mod.httpx, "AsyncClient", lambda *a, **k: _Client(data)):
        got, reasons = asyncio.run(
            service.add_retrieved_with_reasons("我要停机并宽带报装", list(base))
        )

    assert len(got) == 3
    assert any("命中关键词 ['停机', '宽带']" in r for r in reasons)
    assert any("另有 1 个关键词未命中" in r for r in reasons)
    assert any("因access_key重复排除补回候选q: 重复条目" in r for r in reasons)
    assert any("补回 2 条候选" in r for r in reasons)
    # 成功补回也要能定位到具体条目，不能只有汇总句
    assert any("补回候选 access_key=id-2, index=2, q: 补回条目2" in r for r in reasons)
    assert any("补回候选 access_key=id-3, index=3, q: 补回条目3" in r for r in reasons)


def test_add_retrieved_single_id_one_candidate_is_identifiable():
    """复现「按 1 个知识ID查询，补回 1 条候选」：日志必须写明补回的是哪一条。"""
    service = RetrievedAddService()
    base = [_qa(1, "已有条目", access_key="id-1")]

    async def _keywords(*, reasons=None, session=None):
        return ["产品"] + [f"其他关键词{i}" for i in range(40)]

    async def _ids(keyword, *, reasons=None, session=None):
        return ["id-x"] if keyword == "产品" else []

    data = [
        {"id": "id-x", "text": "5元包电提醒+手机报数量超限", "metadata": {"content": "答案正文"}},
    ]
    with patch.object(ra_mod, "get_keywords", _keywords), \
            patch.object(ra_mod, "get_ids", _ids), \
            patch.object(ra_mod.httpx, "AsyncClient", lambda *a, **k: _Client(data)):
        got, reasons = asyncio.run(
            service.add_retrieved_with_reasons("产品[5元包电提醒+手机报]数量超限", list(base))
        )

    assert len(got) == 2
    assert got[1] == {
        "index": 2,
        "access_key": "id-x",
        "question": "5元包电提醒+手机报数量超限",
        "answer": "答案正文",
        "metadata": {},
    }
    assert any("命中关键词 ['产品']" in r for r in reasons)
    assert any("另有 40 个关键词未命中" in r for r in reasons)
    assert any("关键词「产品」查到 1 个知识ID" in r for r in reasons)
    assert any("按 1 个知识ID查询，补回 1 条候选" in r for r in reasons)
    assert any(
        "补回候选 access_key=id-x, index=2, q: 5元包电提醒+手机报数量超限" in r
        for r in reasons
    )


def test_add_retrieved_hit_keyword_with_no_ids_is_reported():
    service = RetrievedAddService()
    base = [_qa(1)]

    async def _keywords(*, reasons=None, session=None):
        return ["停机"]

    async def _ids(keyword, *, reasons=None, session=None):
        if reasons is not None:
            reasons.append(f"关键词召回：关键词「{keyword}」未查到知识ID")
        return []

    with patch.object(ra_mod, "get_keywords", _keywords), \
            patch.object(ra_mod, "get_ids", _ids):
        got, reasons = asyncio.run(
            service.add_retrieved_with_reasons("停机", list(base))
        )
    assert got == base
    assert any("关键词「停机」未查到知识ID" in r for r in reasons)
    assert any("命中关键词均未查到知识ID，未补充候选" in r for r in reasons)


def test_add_retrieved_query_failure_is_reported_instead_of_swallowed():
    service = RetrievedAddService()
    base = [_qa(1)]

    async def _keywords(*, reasons=None, session=None):
        return ["停机"]

    async def _ids(keyword, *, reasons=None, session=None):
        return ["id-9"]

    with patch.object(ra_mod, "get_keywords", _keywords), \
            patch.object(ra_mod, "get_ids", _ids), \
            patch.object(ra_mod.httpx, "AsyncClient",
                         lambda *a, **k: _Client(exc=RuntimeError("上游超时"))):
        got, reasons = asyncio.run(
            service.add_retrieved_with_reasons("停机", list(base))
        )
    assert got == base
    assert any("按知识ID查询失败（RuntimeError: 上游超时）" in r for r in reasons)


def test_keywords_client_non_200_and_non_list_result_are_reported():
    reasons = []

    class _Response:
        status = 503

        async def json(self):
            return {"result": []}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session:
        def get(self, *args, **kwargs):
            return _Response()

        async def close(self):
            return None

    with patch.object(kc_mod.aiohttp, "ClientSession", lambda *a, **k: _Session()):
        out = asyncio.run(kc_mod.get_keywords(reasons=reasons))
    assert out == []
    assert any("HTTP 非200（status=503）" in r for r in reasons)

    reasons2 = []

    class _Response2:
        status = 200

        async def json(self):
            return {"result": {"ids": ["x"]}}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session2:
        def get(self, *args, **kwargs):
            return _Response2()

        async def close(self):
            return None

    with patch.object(kc_mod.aiohttp, "ClientSession", lambda *a, **k: _Session2()):
        out = asyncio.run(kc_mod.get_ids("停机", reasons=reasons2))
    assert out == []
    assert any("返回非列表" in r for r in reasons2)


# ---------- 二、候选筛选 / 择优 / 相似QA ----------

def test_del_candidates_records_llm_failure_and_bad_shape():
    class _LLM:
        def __init__(self):
            self._results = iter([RuntimeError("LLM 超时"), ["bad-shape"]])

        async def invoke_json(self, **kwargs):
            value = next(self._results)
            if isinstance(value, BaseException):
                raise value
            return value

    service = CandidateSelectionService(_LLM())
    qa_list = [
        _qa(1, "问题一", metadata={"过滤规则": "规则A"}),
        _qa(2, "问题二", metadata={"过滤规则": "规则B"}),
    ]
    kept, reasons = asyncio.run(service.del_candidates("用户问题", qa_list))

    assert [item["index"] for item in kept] == [1]
    assert any(
        r.get("retain") == 1 and "保守保留" in r.get("reason", "")
        for r in reasons
    )
    assert any(
        r.get("retain") == 0 and "结构异常" in r.get("reason", "")
        for r in reasons
    )


def test_select_candidates_records_drops_truncation_and_reasons():
    class _LLM:
        async def invoke_json(self, **kwargs):
            return [
                "not-a-dict",
                {"reason": "缺索引"},
                {"candidate_index": 1, "reason": "r1"},
                {"candidate_index": 1, "reason": "重复"},
                {"candidate_index": "x", "reason": "非整数"},
                {"candidate_index": 99, "reason": "映射不到"},
                {"candidate_index": 2, "reason": "r2"},
                {"candidate_index": 3, "reason": "r3"},
                {"candidate_index": 4, "reason": "r4"},
                {"candidate_index": 5, "reason": "r5"},
                {"candidate_index": 6, "reason": "r6"},
                {"candidate_index": 7, "reason": "r7"},
            ]

    service = CandidateSelectionService(_LLM())
    qa_list = [_qa(i, f"问题{i}") for i in range(1, 8)]
    selected, reasons = asyncio.run(
        service.select_candidates_with_reasons("q", "q", "q", qa_list)
    )

    assert len(selected) == 5
    assert any("返回项非字典" in r for r in reasons)
    assert any("缺少 candidate_index" in r for r in reasons)
    assert any("索引重复" in r for r in reasons)
    assert any("索引非整数" in r for r in reasons)
    assert any("映射不到 retrieved_qa" in r for r in reasons)
    assert any("截断排除的候选 2 项" in r and "6" in r and "7" in r for r in reasons)
    assert any("保留 5 条" in r and "r1" in r for r in reasons)

    # 旧签名仍返回列表
    legacy = asyncio.run(service.select_candidates("q", "q", "q", qa_list))
    assert len(legacy) == 5


def test_get_similar_qa_returns_skip_reasons():
    service = GetSimilarQAService()
    emitted = []
    with patch.object(gs_mod, "get_stream_writer", return_value=emitted.append):
        reasons = asyncio.run(service.get_similar_qa(
            retrieved_qa=[],
            candidate_qa=[{"candidate_index": 1, "question": "q", "answer": "a"}],
        ))
    assert len(reasons) == 1
    assert "candidate_index=1" in reasons[0]
    assert emitted[0]["type"] == "get_similar_qa"
    assert emitted[0]["search_results"] == []


def test_candidate_select_emits_recall_rules_filter_and_select_reasons():
    class _RetrievedAdd:
        async def add_retrieved_with_reasons(self, user_query, retrieved_qa):
            return [], ["关键词召回：命中关键词 ['停机']"]

    class _RuleMatch:
        async def rule_match_with_reasons(self, user_query, retrieved_qa):
            return [], ["因命中停止匹配规则排除的候选q: x"]

    class _CandidateSelection:
        async def del_candidates(self, question, qa_list):
            return [], []

        async def select_candidates_with_reasons(self, *args):
            return [], ["候选择优结果：保留 0 条占位", "候选择优结果：未保留任何候选"]

    class _Ctx:
        retrieved_add = _RetrievedAdd()
        rule_match = _RuleMatch()
        candidate_selection = _CandidateSelection()

    emitted = []
    state = {
        "original_question": "停机",
        "cleaned_question": "停机",
        "minimal_question": "停机",
    }
    with patch.object(handlers, "get_stream_writer", return_value=emitted.append):
        asyncio.run(handlers.candidate_select(state, _Ctx()))

    outputs = [e.get("output") for e in emitted]
    assert outputs[0] == "关键词召回：命中关键词 ['停机']"
    assert outputs[1] == "因命中停止匹配规则排除的候选q: x"
    assert outputs[2].startswith("过滤结果：")
    assert outputs[3] == "候选择优结果：保留 0 条占位"
    assert outputs[4] == "候选择优结果：未保留任何候选"
    assert all(
        e["type"] == "logs" and e["current_node"] == "candidate_select"
        and e["node_state"] == "processing" and e["request_id"]
        for e in emitted
    )


def test_get_similar_qa_node_emits_skip_reasons():
    class _Service:
        async def get_similar_qa(self, retrieved_qa, candidate_qa):
            return ["相似QA组装：因 candidate_index=7 在 retrieved_qa 中未找到对应项，跳过该候选"]

    class _Ctx:
        get_similar_qa = _Service()

    emitted = []
    with patch.object(handlers, "get_stream_writer", return_value=emitted.append):
        asyncio.run(handlers.get_similar_qa({}, _Ctx()))
    assert len(emitted) == 1
    assert emitted[0]["type"] == "logs"
    assert emitted[0]["current_node"] == "get_similar_qa"
    assert "candidate_index=7" in emitted[0]["output"]
