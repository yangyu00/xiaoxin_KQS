"""附件展示判断：依据 attachment_exists 与最终回答判断是否展示附件。

不再调用 LLM：判断本质等价于「答案末尾是否显式引用了附件」，
改为确定性检测（变体白名单 + 末尾约束 + 否定排除），零延迟、零模型不确定性。

规则口径（与 answer_generation 的 SOP 第 4 条「回答末尾附加『见附件』」对齐）：
1. 知识条目未标记附件资源时直接不展示；
2. 只在答案末尾窗口内出现的引用短语才算命中；
3. 「见附件」族为肯定信号，前面紧邻否定词的命中不算；
4. 不再把「展示附件」当作肯定信号（原 prompt 第 2 条措辞与第 1 条不一致）。
"""
from __future__ import annotations

import re
from typing import Optional

# 肯定白名单：SOP 要求写「见附件」，下列变体均视为等价引用。
# 「见附件」已覆盖「详见附件 / 参见附件 / 请见附件 / 见附件1 / 见附件：」等写法；
# 「见下方附件」「附件见下方」覆盖方位写法。
# 如需兼容「请展示附件」「见附图」等，在此显式追加即可，并同步补测试。
_ATTACHMENT_PATTERN = re.compile(
    r"见下方附件|附件见下方|见附件"
)

# 命中短语前紧邻的否定词：中间只允许空白，避免误伤前面的引用/说明文字。
_NEGATION_BEFORE = re.compile(
    r"(?:无需|无须|不必|不用|不需要|不需|不展示|不附|未附|没有|不涉及|勿|请勿)\s*$"
)

# 末尾窗口：SOP 要求「末尾附加」，只有落在最后 N 个字符内的命中才有效。
_TAIL_WINDOW_CHARS = 80
# 否定词检查时向前回看的最大字符数。
_NEGATION_LOOKBACK_CHARS = 10


class AttachmentJudgeService:
    """附件展示判断服务：依据 attachment_exists 与最终回答判断是否展示附件。"""

    def __init__(self, llm_client=None):
        # 仅为兼容既有依赖注入保留，服务不再发起任何 LLM 调用。
        self.llm_client = llm_client

    async def attachment_judge(self, attachment_exists: bool,
                               final_answer: Optional[str]) -> bool:
        if not attachment_exists:
            return False

        text = (final_answer or "").strip()
        if not text:
            return False

        tail_start = max(0, len(text) - _TAIL_WINDOW_CHARS)
        for match in _ATTACHMENT_PATTERN.finditer(text):
            # 末尾约束：句中出现的「见附件」不算末尾附加。
            if match.start() < tail_start:
                continue
            prefix = text[max(0, match.start() - _NEGATION_LOOKBACK_CHARS):match.start()]
            if _NEGATION_BEFORE.search(prefix):
                continue
            return True
        return False
