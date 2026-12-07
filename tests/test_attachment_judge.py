"""附件展示判断的确定性规则测试。

不依赖 LLM、网络或任何外部服务；普通 test_* 函数，可被 pytest 直接收集。
"""
from __future__ import annotations

import asyncio

from app.services.attachment_judge import AttachmentJudgeService


def _judge(exists: bool, answer: str | None) -> bool:
    return asyncio.run(AttachmentJudgeService().attachment_judge(exists, answer))


def test_short_circuit_and_empty_answer():
    """无附件资源 / 空答案 / 无关正文一律不展示。"""
    assert _judge(False, "处理结论：详见附件") is False
    assert _judge(True, None) is False
    assert _judge(True, "") is False
    assert _judge(True, "   ") is False
    assert _judge(True, "按标准作业流程为用户办理，已核对套餐状态。") is False


def test_tail_variants_are_recognized():
    """末尾窗口内的「见附件」族变体均命中（SOP 要求的写法与其等价形式）。"""
    variants = (
        "处理结论：见附件",
        "处理结论：详见附件",
        "处理结论：参见附件",
        "处理结论：请详见附件",
        "处理结论：见附件1：资费对照表",
        "处理结论：**见附件**",
        "处理结论：详见下方附件",
        "处理结论：附件见下方",
    )
    for answer in variants:
        assert _judge(True, answer) is True, answer


def test_keyword_outside_tail_is_ignored():
    """SOP 要求「末尾附加」：句中出现的引用不算，末尾命中才算。"""
    filler = "以下是具体操作步骤与核对项。" * 6
    mid_only = "客服回复详见附件中的资费说明。" + filler + "请按上述步骤操作。"
    assert _judge(True, mid_only) is False

    tail_hit = "客服回复详见附件中的资费说明。" + filler + "核对完成，见附件"
    assert _judge(True, tail_hit) is True


def test_negated_phrases_are_ignored():
    """命中短语前紧邻否定词时不展示，避免「无需见附件」被误判为引用。"""
    for answer in (
        "处理结论：无需见附件",
        "处理结论：不需要见附件",
        "处理结论：请不必见附件",
        "处理结论：不用展示附件",
    ):
        assert _judge(True, answer) is False, answer


def test_sop_quote_does_not_override_valid_tail():
    """正文引用了含否定词的 SOP 原文，不影响末尾按规则写下的有效引用。"""
    quote = "标准作业流程说明：若无可展示内容，无需见附件。"
    filler = "已逐项核对用户套餐、账期与受理状态。" * 4
    answer = quote + filler + "核对完成，详见附件"
    assert _judge(True, answer) is True
