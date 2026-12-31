"""预处理阶段 LLM 调用数回归：清洗 / 摘要 / 要素 / 编码 / 附件判断合并为一次抽取。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.services.preprocess_query import PreprocessQueryService
from app.workflow import handlers


class FakeLLM:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls: list[dict] = []

    async def invoke_json(self, **kwargs):
        self.calls.append(kwargs)
        return self.payload

    async def invoke_text(self, *args, **kwargs):  # 合并后不应再走文本调用
        raise AssertionError("预处理不应再单独调用 invoke_text")

    async def invoke_stream(self, *args, **kwargs):
        raise AssertionError("预处理不应调用 invoke_stream")


def _payload(**overrides) -> dict:
    base = {
        "is_meaningless": False,
        "is_error_attachment": False,
        "error_message": "",
        "cleaned_question": "客户咨询某业务",
        "minimal_question": "业务咨询",
        "extracted_info": {
            "product": ["视频彩铃功能"],
            "time": [],
            "phone": ["15020868271"],
            "location": [],
            "privid": [],
            "prodid": ["VRBTProd"],
        },
    }
    base.update(overrides)
    return base


class _Redis:
    async def get(self, key):
        return None

    async def set(self, key, value, expire_seconds=None):
        return True


def _ctx(fake: FakeLLM):
    return SimpleNamespace(
        preprocess_query=PreprocessQueryService(fake),
        redis=_Redis(),
        info_query=SimpleNamespace(parameters=SimpleNamespace(parse_time_range=None)),
    )


def test_node_issues_exactly_one_llm_call():
    fake = FakeLLM(_payload())
    state = {"original_question": "15020868271咨询视频彩铃功能", "additional_info": None}
    patch = asyncio.run(handlers.preprocess_query(state, _ctx(fake)))

    assert len(fake.calls) == 1
    assert "# Output Format" in fake.calls[0]["system_prompt"]
    assert fake.calls[0]["schema"]["required"]
    assert patch["original_question"] == "15020868271咨询视频彩铃功能"
    assert patch["cleaned_question"] == "客户咨询某业务"
    assert patch["minimal_question"] == "业务咨询"
    assert patch["cached_phone"] == "15020868271"
    assert patch["extracted_info"]["prodid"] == "VRBTProd"
    assert patch["extracted_info"]["product"] == ["视频彩铃功能"]


def test_error_attachment_rewrite_costs_one_extra_call():
    fake = FakeLLM(_payload(
        is_error_attachment=True,
        error_message="该用户不满足办理条件",
    ))
    state = {
        "original_question": "根据附件解答",
        "additional_info": "操作失败：该用户不满足办理条件",
    }
    patch = asyncio.run(handlers.preprocess_query(state, _ctx(fake)))

    assert len(fake.calls) == 2  # 一次抽取 + 一次按报错正文清洗
    assert patch["original_question"] == "该用户不满足办理条件"
    assert "该用户不满足办理条件" in fake.calls[1]["user_input"]


def test_legacy_entrypoints_do_not_fan_out_llm_calls():
    fake = FakeLLM(_payload())
    service = PreprocessQueryService(fake)

    assert asyncio.run(service.get_prodid("产品中 VRBTProd 报错", None)) == {
        "prodid": "VRBTProd"
    }
    assert len(fake.calls) == 1

    cleaned = asyncio.run(service.clean_question("查询余额", None, False))
    assert cleaned["cleaned_question"] == "客户咨询某业务"
    assert len(fake.calls) == 2

    assert asyncio.run(service.is_error_attachment(None)) == {
        "is_error": False, "error_message": ""
    }
    assert len(fake.calls) == 2  # 无附件时直接短路


def test_exhausted_fallback_degrades_to_original_question():
    """内容级重试耗尽返回 {} 时，归一后仍是可用的原始问题 + 空要素。"""
    fake = FakeLLM({})
    result = asyncio.run(
        PreprocessQueryService(fake).extract_all("怎么重置密码", None)
    )

    assert result["original_question"] == "怎么重置密码"
    assert result["cleaned_question"] == "怎么重置密码"
    assert result["minimal_question"] == ""
    assert result["extracted_info"]["prodid"] == ""
    assert all(
        isinstance(result["extracted_info"][key], list)
        for key in ("product", "time", "phone", "location", "privid")
    )
