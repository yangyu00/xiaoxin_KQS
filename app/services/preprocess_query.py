"""问题预处理：一次结构化 LLM 抽取 + 纯正则补充。

改造前预处理阶段会并发发起 3~5 次互不依赖的 LLM 调用（清洗 / 摘要 / 编码 /
无意义判断 / 报错附件判断），报错附件还要再清洗一轮。这里合并为一次
``invoke_json`` 结构化抽取，把清洗、摘要、要素、编码与附件判断放在同一份
输出契约里；正则类抽取（errinfo / inv_id / prodname / 号码）不调用模型，
由工作流节点叠加到结果上。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

from app.infrastructure.phone import build_phone_extraction_rule


# prodname 专用硬编码正则（不经过任何提示词 / LLM）：按顺序尝试，命中即停。
# 模式一：取「包[]」里 [] 中的内容（第一个出现的「包[]」）。
# 模式二：取「奖品[]」里 [] 中的内容（第一个出现的「奖品[]」）。
# 模式三：取「产品[]」里 [] 中的内容（第一个出现的「产品[]」）。
# 放在最后，保持原有 包[] / 奖品[] 优先级不变；方括号内容不允许嵌套 []，
# 因此「产品[5元包电提醒+手机报]SIP业务限制类型为按数量限制，最小数量为[1]」
# 只取紧跟「产品」的第一个方括号，不会误吃后面的数量 [1] / [0]。
_PRODNAME_PATTERNS = (
    re.compile(r'包\[([^\[\]]*)\]'),
    re.compile(r'奖品\[([^\[\]]*)\]'),
    re.compile(r'产品\[([^\[\]]*)\]'),
)

# 编码提取的「特殊模式」：第一个候选是干扰项，取第二个（与原 get_prodid 一致）。
_SPECIAL_PRODID_PATTERN = re.compile(
    r"无删除权限.*?禁止退订.*?6781001.*?优惠.*?自定义错误提示"
)
_INFO_KEYS = ("product", "time", "phone", "location", "privid", "prodid")

# 结构化输出契约：一次调用产出全部预处理结果，校验失败由 LLMService 做内容级重试。
_EXTRACT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": [
        "is_meaningless", "is_error_attachment", "error_message",
        "cleaned_question", "minimal_question", "extracted_info",
    ],
    "properties": {
        "is_meaningless": {"type": "boolean"},
        "is_error_attachment": {"type": "boolean"},
        "error_message": {"type": "string"},
        "cleaned_question": {"type": "string"},
        "minimal_question": {"type": "string"},
        "extracted_info": {"type": "object"},
    },
}

# 合并了原 judge_prompt / _clean_task / _minimal_task / get_prodid /
# is_error_attachment 五份提示词的规则要点。
_EXTRACT_PROMPT = """
# Role
你是客服问答系统的问题预处理助手。一次输入同时完成五项任务，并只输出一个 JSON 对象：
1. 判断用户问题是否无实质意图（is_meaningless）；
2. 判断附件是否为报错截图并提取核心错误描述（is_error_attachment / error_message）；
3. 抽取结构化要素（extracted_info）；
4. 生成深度清洗后的问题（cleaned_question）；
5. 生成极简问题摘要（minimal_question）。

# Input
用户输入包含两段：`【用户问题】` 为用户的文字提问，`【用户所传附件信息】`
为附件（截图）抽取出的文本，可能缺失。所有任务都以这两段文本为输入。

# Task 1 · is_meaningless
仅当问题只是「根据附件解答」「看图片」「帮我处理一下」等无实质信息的指令时置 true；
含具体问题（如「为什么扣费」「查询余额」）置 false。拿不准时置 false。

# Task 2 · 报错附件
仅当存在附件文本，且该文本描述了某个操作或业务的「失败 / 错误 / 异常 / 无法 / 未成功」时，
is_error_attachment 置 true，并把紧随负面词汇之后、描述具体问题的核心短语或句子写入
error_message（简洁，不含「温馨提示」「错误代码」等标签与解决建议）。
普通业务介绍、广告或无明确操作结果的页面置 false 且 error_message 为 ""。
无附件文本时一律置 false、error_message 为 ""。

# Task 3 · extracted_info（均为字符串列表，即使为空也保留字段）
- "product"：所有形如 [名称] / [名称:编码] 的内容（不含方括号），以及具体的、
  有特定名称的通信产品/套餐/业务/权益（如"飞享套餐"、"5G智享包"、"视频彩铃"）。
  **严禁提取**通用描述性名词、属性词或类别词，如"限速产品""上网功能""优惠活动"
  "具体业务""某业务"，它们只作为上下文描述。
- "time"：如"昨天""上周五""2024年3月"等时间表达。
- "phone"：用户号码，包含 11 位手机号（如 15020868271）、固话与 12 位区号号码
  （3 位区号 + 9 位数字，如 531000716709）。客服热线如 10086 不视为 phone。
__PHONE_RULE__
- "location"：营业厅、城市、区域等地点描述。
- "privid"：作为优惠名称或标识出现的编码，通常含字母、数字、下划线、点号
  （如 PRIV20210912737.999、gl.base.596440_xjt_24.500）。
- "prodid"：作为产品名称或标识出现的编码（如 VRBTProd、VOLTE_GH、gl.base.zzywb1105.536）。
  编码无法明确判断属于"优惠"还是"产品"时（例如 gl.base 开头），privid 与 prodid 均填入。
  未找到时两者为空列表。

# Task 4 · cleaned_question（深度清洗，必须语法通顺、语义完整）
- 替换所有 `[...]` 为 `[]`；
- 删除所有 time / phone / location 片段（不留占位符）；
- 具体产品名做主语（"是""包含""办理"等动词前）时直接删除；无论是否被提取，
  出现在"不是""非""没有""无法"等否定词或介词后必须原词保留，严禁替换成"某业务"；
- 主语重构：删除产品名后若主语缺失，按紧邻宾语属性补全（含"流量""速率""套餐"
  -> "此用户的套餐"；含"通话""短信""语音" -> "此用户的号码"；否则"客户"）；
- 去重与流畅度：不得出现"某业务不是某业务"这类逻辑死循环，"是""包含"后要有明确宾语。

# Task 5 · minimal_question（建议 4-10 字，客观陈述，不带前缀与情绪）
- 实体泛化：具体产品 / 项目 / 软件名 -> "产品""服务""该业务"；人名 / 地名 / ID
  -> "用户""客户""对象"；
- 数值脱敏：不保留具体数字、金额、时长、版本号，只概括状态（"异常""不符""错误""缺失"）；
- 去噪聚焦：删除客套话、背景描述与操作过程，直接描述结果。

# Output Format
严格输出一个合法 JSON 对象，不要任何额外文字、注释或 markdown 代码块：
{
  "is_meaningless": false,
  "is_error_attachment": false,
  "error_message": "",
  "cleaned_question": "处理后的句子",
  "minimal_question": "核心问题描述",
  "extracted_info": {
    "product": [], "time": [], "phone": [], "location": [],
    "privid": [], "prodid": []
  }
}

【示例1】输入："15020868271昨天咨询视频彩铃功能"
输出：{"is_meaningless": false, "is_error_attachment": false, "error_message": "",
"cleaned_question": "客户咨询某业务", "minimal_question": "视频彩铃功能咨询",
"extracted_info": {"product": ["视频彩铃功能"], "time": ["昨天"],
"phone": ["15020868271"], "location": [], "privid": [], "prodid": []}}

【示例2】输入："请至少选择产品[视频彩铃:VRBTProd]所依赖的产品[高清语音:VOLTE_GH]中的一个。"
输出：{"is_meaningless": false, "is_error_attachment": false, "error_message": "",
"cleaned_question": "请至少选择产品[]所依赖的产品[]中的一个", "minimal_question": "产品依赖选择",
"extracted_info": {"product": [], "time": [], "phone": [], "location": [],
"privid": [], "prodid": ["VRBTProd", "VOLTE", "VOLTE_GH"]}}
""".replace("__PHONE_RULE__", build_phone_extraction_rule())


def _as_list(value: Any) -> list[str]:
    """模型字段柔性归一：非列表的可取整串，其余返回空列表。"""
    if isinstance(value, list):
        return [str(v) for v in value if v is not None and str(v) != ""]
    if isinstance(value, str) and value.strip():
        return [value]
    return []


def _pick_prodid(prodid_list: list[str], privid_list: list[str], text: str) -> str:
    """与原 get_prodid 同口径：合并去重后取文本中最先出现的 ID。"""
    all_ids: list[str] = []
    seen: set[str] = set()
    for pid in [*prodid_list, *privid_list]:
        if pid and pid not in seen:
            seen.add(pid)
            all_ids.append(pid)
    if not all_ids:
        return ""
    if _SPECIAL_PRODID_PATTERN.search(text) and len(all_ids) > 1:
        return all_ids[1]
    positions = [(text.find(pid), pid) for pid in all_ids if text.find(pid) != -1]
    return min(positions)[1] if positions else all_ids[0]


class PreprocessQueryService:
    """一次结构化抽取 + 纯正则补充；兼容入口保留但不额外发起 LLM 调用。"""

    def __init__(self, llm_client):
        self.llm_client = llm_client

    # ---- 主入口：单次 LLM 调用 ----

    async def extract_all(
        self,
        question: str,
        additional_info: Optional[str] = None,
        *,
        skip_question_rewrite: bool = False,
    ) -> Dict[str, Any]:
        """一次调用产出清洗 / 摘要 / 要素 / 编码 / 附件判断的完整结果。

        ``skip_question_rewrite`` 供「报错附件正文替换提问」的第二轮清洗使用：
        不再改写提问，也不再做附件判断，避免循环触发。
        """
        question = str(question or "")
        extra = str(additional_info) if additional_info else ""
        user_input = f"【用户问题】\n{question}"
        if extra:
            user_input += f"\n\n【用户所传附件信息】\n{extra}"

        raw = await self.llm_client.invoke_json(
            system_prompt=_EXTRACT_PROMPT,
            user_input=user_input,
            fallback={},
            schema=_EXTRACT_SCHEMA,
        )
        return self._normalize(
            raw,
            question=question,
            additional_info=extra,
            text=user_input,
            skip_question_rewrite=skip_question_rewrite,
        )

    @staticmethod
    def _normalize(
        raw: Any,
        *,
        question: str,
        additional_info: str,
        text: str,
        skip_question_rewrite: bool,
    ) -> Dict[str, Any]:
        """把模型输出（或内容级重试耗尽后的 {}）归一成稳定的内部结构。"""
        data = raw if isinstance(raw, dict) else {}
        info = data.get("extracted_info")
        info = info if isinstance(info, dict) else {}
        extracted_info: Dict[str, Any] = {
            key: _as_list(info.get(key)) for key in _INFO_KEYS
        }
        privid_list = extracted_info["privid"]
        prodid_list = extracted_info["prodid"]
        # 下游只需要单值的 prodid；列表形态保留在 privid 一侧备查。
        extracted_info["prodid"] = _pick_prodid(prodid_list, privid_list, text)

        is_meaningless = bool(data.get("is_meaningless", False))
        is_error = bool(data.get("is_error_attachment", False)) and bool(additional_info)
        error_message = str(data.get("error_message") or "") if is_error else ""

        cleaned = data.get("cleaned_question")
        cleaned_question = (
            str(cleaned) if isinstance(cleaned, str) and cleaned.strip() else question
        )
        minimal = data.get("minimal_question")
        minimal_question = (
            str(minimal).strip().strip('"').strip("'").strip()
            if isinstance(minimal, str) else ""
        )

        if skip_question_rewrite:
            original_question = question or additional_info
        elif is_meaningless and additional_info:
            original_question = additional_info
        elif not question and additional_info:
            original_question = additional_info
        else:
            original_question = question

        return {
            "original_question": original_question,
            "cleaned_question": cleaned_question,
            "minimal_question": minimal_question,
            "extracted_info": extracted_info,
            "is_meaningless": is_meaningless,
            "is_error_attachment": False if skip_question_rewrite else is_error,
            "error_message": "" if skip_question_rewrite else error_message,
        }

    # ---- 兼容入口：复用同一次抽取的结果，不再各自发起 LLM 调用 ----

    async def clean_question(
        self,
        original_question: str,
        additional_info: Optional[str],
        is_error_attachment: bool,
    ) -> Dict[str, Any]:
        """兼容原签名；返回清洗 / 摘要 / 要素视图。"""
        result = await self.extract_all(
            original_question, additional_info,
            skip_question_rewrite=is_error_attachment,
        )
        return {
            "original_question": result["original_question"],
            "minimal_question": result["minimal_question"],
            "cleaned_question": result["cleaned_question"],
            "extracted_info": result["extracted_info"],
        }

    async def get_prodid(
        self, original_question: str, additional_info: Optional[str]
    ) -> Dict[str, Any]:
        """兼容原签名；prodid 已由结构化抽取给出。"""
        result = await self.extract_all(original_question, additional_info)
        return {"prodid": result["extracted_info"]["prodid"]}

    async def is_error_attachment(self, additional_info: Optional[str]) -> Dict[str, Any]:
        """兼容原签名；无附件时直接短路，不产生 LLM 调用。"""
        if not additional_info:
            return {"is_error": False, "error_message": ""}
        result = await self.extract_all("", additional_info)
        return {
            "is_error": result["is_error_attachment"],
            "error_message": result["error_message"],
        }

    # ---- 纯正则补充（不调用 LLM）----

    async def extract_err_info(self, original_question: str, additional_info: Optional[str]) -> str:
        all_text = str(original_question) + "。" + str(additional_info)
        if not all_text or "自定义错误提示：" not in all_text:
            return ""

        word_pattern = r'[^\s，,。；;！!？?、]+'
        pattern = (
            rf'自定义错误提示：\s*(?P<msg>{word_pattern}'
            rf'(?:[，,]|\s+(?=不允许|不满足|且))(?:不允许|不满足|且){word_pattern}'
            rf'|{word_pattern})'
        )
        match = re.search(pattern, all_text)
        if not match:
            return ""
        msg = match.group('msg')
        msg = re.sub(r'\[[^\u4e00-\u9fff]*\]\s*$', '', msg)
        return msg.strip()

    async def extract_inv_id(self, original_question: str, additional_info: Optional[str]) -> str:
        """提取"资源序号"后间隔 1-2 个任意字符的多位连续数字。"""
        all_text = str(original_question) + "。" + str(additional_info)
        if not all_text or "资源序号" not in all_text:
            return ""
        match = re.search(r'资源序号\D{0,2}(\d{5,})', all_text)
        return match.group(1) if match else ""

    async def extract_prodname(self, original_question: str, additional_info: Optional[str]) -> str:
        """提取产品名称：只走硬编码正则，不经过任何提示词 / LLM。

        按顺序尝试「包[]」→「奖品[]」→「产品[]」，命中即停；均未命中返回 ""。
        """
        all_text = str(original_question) + "。" + str(additional_info)
        for pattern in _PRODNAME_PATTERNS:
            match = pattern.search(all_text)
            if match:
                prodname = match.group(1).strip()
                if prodname:
                    return prodname
        return ""
