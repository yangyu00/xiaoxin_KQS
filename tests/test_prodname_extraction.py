"""prodname 提取回归测试：纯硬编码正则，不调用任何提示词 / LLM。"""
from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from app.services.preprocess_query import PreprocessQueryService

CASES = [
    # 模式一：取「包[]」里 [] 中的内容
    (
        "15053128008    包[新飞享+必选包]下订购产品的数量不能超过3个",
        None,
        "新飞享+必选包",
    ),
    # 两种模式同时出现时，按顺序命中模式一即停
    (
        "包[新飞享+必选包]下订购产品的数量不能超过3个 奖品[干扰奖品]",
        None,
        "新飞享+必选包",
    ),
    # 模式二：取第一个出现的「奖品[]」，不是最后一个，也不是其它 []
    (
        "档1: [全省消费券礼遇活动-180元]失败：奖品[2.13--WIFI6路由器180元（带货上门）]"
        "依赖的奖品[2.13--WIFI6路由器180元(绑定终端爱件受理)]不存在，奖品依赖关系！[ms-6kn9v]",
        None,
        "2.13--WIFI6路由器180元（带货上门）",
    ),
    (
        "档1：奖品[第一个奖品]依赖的奖品[第二个奖品]不存在",
        None,
        "第一个奖品",
    ),
    # 无「包[]」/「奖品[]」时返回空串
    (
        "客户咨询余额，[全省消费券礼遇活动-180元]失败！[ms-6kn9v]",
        None,
        "",
    ),
    # 「包[]」内容为空时不阻断后续模式
    (
        "包[] 奖品[实际产品] 奖品[第二个产品]",
        None,
        "实际产品",
    ),
    # original_question 与 additional_info 拼接后同样生效
    (
        "请看下附件",
        "包[附件里的必选包]数量超限",
        "附件里的必选包",
    ),
    # 模式三：产品[]；只取紧跟「产品」的方括号，不取后面的数量 [1] / [0]
    (
        "产品[5元包电提醒+手机报]SIP业务限制类型为按数量限制，"
        "最小数量为[1],最大数量为[1],当前数量为[0]",
        None,
        "5元包电提醒+手机报",
    ),
    # 原有优先级不变：包[] 与 产品[] 同时出现时命中模式一即停
    (
        "包[新飞享+必选包] 产品[5元包电提醒+手机报]SIP业务限制类型为按数量限制",
        None,
        "新飞享+必选包",
    ),
    # 「产品[]」内容为空时返回空串，不误取其它方括号
    (
        "产品[] SIP业务限制类型为按数量限制，最小数量为[1]",
        None,
        "",
    ),
    # 产品[] 出现在附件正文里同样生效
    (
        "这个也要入参prodname",
        "产品[5元包电提醒+手机报]SIP业务限制类型为按数量限制",
        "5元包电提醒+手机报",
    ),
]


@pytest.mark.parametrize("question,additional,expected", CASES)
def test_extract_prodname(question, additional, expected):
    llm = Mock()  # 任何 LLM / 提示词调用都会让下面的断言失败
    service = PreprocessQueryService(llm)
    assert asyncio.run(service.extract_prodname(question, additional)) == expected
    llm.invoke_json.assert_not_called()
    llm.invoke_text.assert_not_called()
    llm.invoke_stream.assert_not_called()
