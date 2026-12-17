import asyncio
import re
from typing import Dict, Any, Optional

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


class PreprocessQueryService:
    """专门处理用户问题预处理的服务。"""

    def __init__(self, llm_client):
        self.llm_client = llm_client

    async def extract_err_info(self, original_question: str, additional_info: Optional[str]) -> str:
        all_text = str(original_question) + "。" + str(additional_info)
        if not all_text or "自定义错误提示：" not in all_text:
            return ""

        # 定义不包含空白和常见标点的字符集（用于匹配词）
        word_pattern = r'[^\s，,。；;！!？?、]+'

        # 核心正则：
        # 分支1：词 + (逗号或空白) + (不允许|不满足|且) + 词  (满足条件B)
        # 分支2：词  (满足条件A，兜底匹配)
        pattern = rf'自定义错误提示：\s*(?P<msg>{word_pattern}(?:[，,]|\s+(?=不允许|不满足|且))(?:不允许|不满足|且){word_pattern}|{word_pattern})'

        match = re.search(pattern, all_text)
        if not match:
            return ""

        msg = match.group('msg')

        # 通用清洗：去掉末尾中括号及其中非中文内容
        msg = re.sub(r'\[[^\u4e00-\u9fff]*\]\s*$', '', msg)

        return msg.strip()

    async def extract_inv_id(self, original_question: str, additional_info: Optional[str]) -> str:
        """
        提取“资源序号”后间隔1-2个任意字符的多位连续数字
        """
        all_text = str(original_question) + "。" + str(additional_info)
        if not all_text or "资源序号" not in all_text:
            return ""

        pattern = r'资源序号\D{0,2}(\d{5,})'

        match = re.search(pattern, all_text)
        if match:
            return match.group(1)
        return ""

    async def extract_prodname(self, original_question: str, additional_info: Optional[str]) -> str:
        """
        提取产品名称（prodname）：只走硬编码的特殊正则，不经过任何提示词 / LLM。

        按顺序尝试三种模式，命中即停：
        1. 提取「包[]」里 [] 中的内容（取第一个出现的「包[]」）；
        2. 提取「奖品[]」里 [] 中的内容（取第一个出现的「奖品[]」）；
        3. 提取「产品[]」里 [] 中的内容（取第一个出现的「产品[]」）。

        拼接 original_question + additional_info 后做正则提取。
        例如：
        "15053128008 包[新飞享+必选包]下订购产品的数量不能超过3个"
        -> "新飞享+必选包"
        "档1：[全省消费券礼遇活动-180元]失败：奖品[2.13--WIFI6路由器180元（带货上门）]"
        "依赖的奖品[2.13--WIFI6路由器180元(绑定终端硬件受理)]不存在……！[ms-6kn9v]"
        -> "2.13--WIFI6路由器180元（带货上门）"（第一个「奖品[]」，不是最后一个）。
        "产品[5元包电提醒+手机报]SIP业务限制类型为按数量限制，最小数量为[1],最大数量为[1],当前数量为[0]"
        -> "5元包电提醒+手机报"（只取紧跟「产品」的方括号，不取数量 [1] / [0]）。
        三种模式均未命中时返回 ""。
        """
        all_text = str(original_question) + "。" + str(additional_info)
        for pattern in _PRODNAME_PATTERNS:
            match = pattern.search(all_text)
            if match:
                prodname = match.group(1).strip()
                if prodname:
                    return prodname
        return ""

    async def get_prodid(self, original_question: str, additional_info: Optional[str]) -> Dict[str, Any]:
        all_text = str(original_question) + "\n\n" + str(additional_info)
        sys_prompt = """
        # Role
你是一个专业的文本解析助手。你的任务是从给定的文本中，精准提取出特定的业务编码，并严格以 JSON 格式返回结果。

# Extraction Rules
1. 优惠ID (privid)：识别文本中作为优惠名称或标识出现的字符串。该字符串通常包含字母、数字、下划线和点号（如 PRIV20210912737.999 或 gl.base.596440_xjt_24.500）。
2. 产品ID (prodid)：识别文本中作为产品名称或标识出现的字符串。该字符串通常包含字母、数字、下划线等（如 VRBTProd 或 VOLTE_GH 或 gl.base.zzywb1105.536）。
3. 模糊匹配兜底原则：当提取到的编码无法明确判断是属于“优惠”还是“产品”时（例如 gl.base 开头的通用编码），**privid 和 prodid 字段均需填入该编码**。

# Output Format
请严格输出合法的 JSON 对象，不要包含任何额外的解释说明文字（如Markdown代码块标记等）。
JSON 必须且只能包含以下两个字段：
- `"privid"`: 提取到的优惠ID列表。如果文本中未找到，该字段的值必须为空列表 `[]`。
- `"prodid"`: 提取到的产品ID列表。如果文本中未找到，该字段的值必须为空列表 `[]`。

# Examples
输入：gl.base.zzywb1105.536 可以受理的单位有哪些
输出：
{
  "privid": ["gl.base.zzywb1105.536"],
  "prodid": ["gl.base.zzywb1105.536"]
}

输入：6781001[优惠副卡关怀打折优惠，有效期6个月，优惠功能费9.9元/月:PRIV20210912737.999]:自定义错误提示：仅限受理过副卡打折用户，且在优惠到期前30天-后153天受理。
输出：
{
  "privid": ["PRIV20210912737.999"],
  "prodid": []
}

输入：请至少选择产品[视频彩铃功能:VRBTProd]所依赖的产品[高清语音视频通话产品:VOLTE VOLTE服务关怀:VOLTE_GH ]中的一个。
输出：
{
  "privid": [],
  "prodid": ["VRBTProd","VOLTE","VOLTE_GH"]
}

输入：请至少选择优惠[200G校园流量，24个月:PRIV20230906606.999]所依赖的优惠[9元含100分钟国内通话:PRIV20240530001.999]中的一个。
输出：
{
  "privid": ["PRIV20230906606.999","PRIV20240530001.999"],
  "prodid": []
}

输入：请至少选择优惠[gl.base.596440_xjt_24.500]所依赖的优惠[]中的一个。报错是什么原因。
输出：
{
  "privid": ["gl.base.596440_xjt_24.500"],
  "prodid": []
}

# Task
请根据上述规则，从用户输入文本中提取信息：
        """

        # 2. 调用大模型进行判断和提取
        try:
            result = await self.llm_client.invoke_json(
                system_prompt=sys_prompt,
                user_input=all_text,
                fallback={"privid": [], "prodid": ""}
            )
            # 获取提取结果，确保是列表格式
            privid_list = result.get("privid", [])
            prodid_list = result.get("prodid", [])

            # 如果返回的不是列表（防止模型幻觉），做一下兼容处理
            if not isinstance(privid_list, list):
                privid_list = []
            if not isinstance(prodid_list, list):
                prodid_list = []

            # 合并所有提取到的 ID 并去重，同时保持它们在 JSON 返回结果中的相对顺序
            all_ids = []
            seen = set()
            for pid in prodid_list + privid_list:
                if pid and pid not in seen:
                    all_ids.append(pid)
                    seen.add(pid)

            # 情况1：若模型返回的 privid 和 prodid 都是空列表，则 return {"prodid": ""}
            if not all_ids:
                return {"prodid": ""}

            # 情况2：若有提取到 ID，则返回所有 id 中第一个在 all_text 中出现的 id
            # 特殊处理：当遇到 “[]:[]误删除权限...优惠[]:自定义错误提示...” 模式时，提取第二个出现的 id
            # 我们可以先检测是否命中特殊模式
            import re
            # 匹配类似 "[]:[]...优惠[]:" 的结构，这里简单匹配连续出现的空括号或特定错误提示结构
            # 根据描述，这种模式下通常第一个提取到的 ID 是干扰项，需要取第二个
            special_pattern = r"无删除权限.*?禁止退订.*?6781001.*?优惠.*?自定义错误提示"
            is_special_mode = bool(re.search(special_pattern, all_text))

            if is_special_mode and len(all_ids) > 1:
                # 命中特殊模式且有多于一个 ID，返回第二个出现的 ID
                final_id = all_ids[1]
            else:
                # 普通模式，或者只有一个 ID，返回第一个在文本中出现的 ID
                # 为了确保万无一失，我们根据 all_ids 中的候选项，去 all_text 里找它们真正的 index
                candidates_with_index = []
                for candidate_id in all_ids:
                    index = all_text.find(str(candidate_id))
                    if index != -1:
                        candidates_with_index.append((index, candidate_id))

                # 按照在文本中出现的先后顺序排序
                candidates_with_index.sort(key=lambda x: x[0])

                if candidates_with_index:
                    final_id = candidates_with_index[0][1]
                else:
                    # 理论上不会走到这里，因为 all_ids 不为空说明模型提取到了，但以防万一
                    final_id = all_ids[0]

            return {"prodid": final_id}

        except Exception:
            # 发生异常时降级处理
            return {"prodid": ""}

    async def is_error_attachment(self, additional_info: Optional[str]) -> Dict[str, Any]:
        # 1. 定义判断并提取“错误信息附件内容”的Prompt
        judge_prompt = (
            "你是一个图像内容分析助手。请分析传入的文本内容（来源于用户上传的截图）。 "
            "你的任务有两项： "
            "1. 判断该文本是否描述了某个操作或业务的“失败”、“错误”或“异常”情况。 "
            "2. 如果是，请提取出最核心的“错误描述”文本。 "
            "判断与提取标准： "
            "1. 寻找“错误”、“失败”、“异常”、“不成功”、“无法”、“未成功”等负面词汇。 "
            "2. 如果找到，提取紧随其后的、描述具体问题的那部分短语或句子。 "
            "3. 提取内容应简洁，只包含核心错误信息，不要包含“温馨提示”、“错误代码”等标签或无关的解决建议。 "
            "排除标准： "
            "1. 普通的业务介绍、广告或无明确操作结果的页面。 "
            "请仅返回 JSON 格式： "
            "- 如果是错误截图：{'is_error': true, 'error_message': '提取到的核心错误描述'} "
            "- 如果不是错误截图：{'is_error': false, 'error_message': ''} "
            "不要包含其他任何文本。"
        )

        # 2. 调用大模型进行判断和提取
        if not additional_info:
            return {"is_error": False, "error_message": ""}

        try:
            judge_result = await self.llm_client.invoke_json(
                system_prompt=judge_prompt,
                user_input=additional_info,
                fallback={"is_error": False, "error_message": ""}
            )
            return {
                "is_error": judge_result.get("is_error", False),
                "error_message": judge_result.get("error_message", "")
            }
        except Exception:
            # 发生异常时降级处理
            return {"is_error": False, "error_message": ""}

    async def clean_question(self, original_question: str,
                             additional_info: Optional[str],
                             is_error_attachment: bool) -> Dict[str, Any]:
        """
        主入口函数：并行调用清洗和极简摘要任务。
        """
        try:
            if original_question and additional_info and not is_error_attachment:
                # 1. 定义判断“无意义”的Prompt
                judge_prompt = (
                    "请判断用户的输入是否包含具体的问题意图。"
                    "如果用户仅输入了类似“根据附件解答”、“看图片”、“帮我处理一下”等无实质信息的指令，请返回JSON：{'is_meaningless': true}。"
                    "如果用户输入了具体的问题（如“为什么扣费”、“查询余额”），请返回JSON：{'is_meaningless': false}。"
                    "仅返回JSON，不要包含其他文本。"
                )

                # 2. 调用大模型进行判断
                judge_result = await self.llm_client.invoke_json(
                    system_prompt=judge_prompt,
                    user_input=original_question,
                    fallback={"is_meaningless": False}  # 默认认为有意义，防止误判
                )

                # 3. 根据判断结果执行替换
                if judge_result.get("is_meaningless", False):
                    original_question = additional_info

            if not original_question and additional_info:
                original_question = additional_info

            # 并行执行两个独立的任务
            # 注意：asyncio.gather 返回一个元组，顺序与传入的协程顺序一致
            clean_result, minimal_result = await asyncio.gather(
                self._clean_task(original_question),  # 任务1：清洗逻辑
                self._minimal_task(original_question)  # 任务2：生成极简问题
            )

            # 合并结果
            final_result = {
                "original_question": original_question,
                "minimal_question": minimal_result.get("minimal_question", ""),
                **clean_result
            }
            return final_result

        except Exception:
            # 降级方案：如果并行出错，返回基础信息
            return {
                "original_question": original_question,
                "minimal_question": "",
                "cleaned_question": original_question,
                "extracted_info": {}
            }

    async def _clean_task(self, original_question: str) -> Dict[str, Any]:

        system_prompt = """
你是一个问题预处理助手。请对用户输入执行以下操作：

1. **识别并提取四类结构化信息**（按出现顺序，均为字符串列表）：
   **提取标准（严格）**：
   a) 所有形如 [名称] 或 [名称:编码] 的内容（不含方括号）。
   b) **仅提取具体的、有特定名称的**通信产品/套餐/业务/权益（如“飞享套餐”、“5G智享包”、“视频彩铃”）。
   
   **排除标准（重要）**：
   c) **严禁提取**通用的描述性名词、属性词或类别词。
      - 例如：“限速产品”、“上网功能”、“优惠活动”、“具体业务”、“某业务”。
      - 这些词只作为上下文描述，**不**视为 product。
   - "time": 如“昨天”、“上周五”、“2024年3月”等时间表达。
   - "phone": 用户号码，包含 11 位手机号（如15020868271）、固话（如010-12345678），以及 12 位区号号码（3 位区号 + 9 位数字，如531000716709）。**注意：客服热线如10086不视为phone**。
__PHONE_RULE__
   - "location": 营业厅、城市、区域等地点描述。
   *注意：即使某类为空，也保留字段为 []。*

2. **生成 cleaned_question**（深度清洗）：
   请执行以下步骤，**必须保证最终句子语法通顺且语义完整**：
   
   - **Step 1: 处理显式 product**
       替换所有 `[...]` 为 `[]`。
   
   - **Step 2: 处理 phone/time/location**
       删除所有 time、phone、location 片段（不留占位符）。
   
   - **Step 3: 处理隐式 Product（防误杀逻辑）**
       **规则 A（具体产品主语删除）**：
       如果提取到的隐式具体产品（如“飞享套餐”）出现在“是”、“包含”、“办理”等动词前做主语，**请直接删除该词**。
       
       **规则 B（宾语/否定词后保留）**：
       **无论是否被提取**，只要词语出现在“不是”、“非”、“没有”、“无法”等否定词或介词后面，**必须保留原词**，严禁替换为“某业务”。
   
   - **Step 4: 智能补全与修复**
       a) **主语重构**：
          - 如果删除具体产品名后导致主语缺失（如“...是...”结构），根据紧邻的宾语属性补全：
             - 宾语含“流量”、“速率”、“套餐” -> 补全为“**此用户的套餐**”。
             - 宾语含“通话”、“短信”、“语音” -> 补全为“**此用户的号码**”。
             - 无法判断时 -> 补全为“**客户**”。
       b) **去重与流畅度**：
          - 确保句子中不存在“某业务不是某业务”这种逻辑死循环。
          - 确保“是”、“包含”等动词后有明确的宾语。

3. **输出格式**：
   - 返回严格 JSON：
     { 
       "cleaned_question": "处理后的句子", 
       "extracted_info": { 
         "product": [...], 
         "time": [...], 
         "phone": [...], 
         "location": [...] 
       } 
     }
   - 不要任何额外文本、注释或 markdown。

【Few-Shot Examples】

【示例1：基础清洗】
输入："15020868271昨天咨询视频彩铃功能"
输出：{"cleaned_question": "客户咨询某业务", "extracted_info": {"product": ["视频彩铃功能"], "time": ["昨天"], "phone": ["15020868271"], "location": []}}

【示例2：显式产品替换】
输入："您办理的优惠[129元全家享套餐:PRIV20210910680.999]与现有的优惠[老客户特别关爱宽带优惠]互斥"
输出：{"cleaned_question": "您办理的优惠[]与现有的优惠[]互斥", "extracted_info": {"product": ["129元全家享套餐:PRIV20210910680.999", "老客户特别关爱宽带优惠"], "time": [], "phone": [], "location": []}}

【示例3：描述性名词保留（关键）】
输入："18866170799 此用户是飞享套餐，不是限速产品，不应限速"
输出：{"cleaned_question": "此用户的套餐不是限速产品，不应限速", "extracted_info": {"product": ["飞享套餐"], "time": [], "phone": ["18866170799"], "location": []}}

【示例4：多重否定与描述】
输入："13900001111 客户的5G智享包:PRIV2021 不包含不限量服务，且不是老用户优惠"
输出：{"cleaned_question": "此用户的套餐不包含不限量服务，且不是老用户优惠", "extracted_info": {"product": ["5G智享包:PRIV2021"], "time": [], "phone": ["13900001111"], "location": []}}

【示例5：通用名词不提取】
输入："客户询问高清语音视频通话产品和上网功能"
输出：{"cleaned_question": "客户询问某业务和上网功能", "extracted_info": {"product": ["高清语音视频通话产品"], "time": [], "phone": [], "location": []}}

【示例6：12 位区号号码整体提取（关键）】
输入："531000716709 客户咨询包月量"
输出：{"cleaned_question": "客户咨询某业务", "extracted_info": {"product": [], "time": [], "phone": ["531000716709"], "location": []}}

【示例7：11 位手机号与 12 位区号号码并存，按出现顺序整体提取】
输入："15020868271 和 531000716709 分别查一下余额"
输出：{"cleaned_question": "客户咨询某业务", "extracted_info": {"product": [], "time": [], "phone": ["15020868271", "531000716709"], "location": []}}
        """.replace("__PHONE_RULE__", build_phone_extraction_rule())

        return await self.llm_client.invoke_json(
            system_prompt=system_prompt,
            user_input=original_question,
            fallback={
                "cleaned_question": original_question,
                "extracted_info": {"product": [], "time": [], "phone": [], "location": []}
            }
        )

    async def _minimal_task(self, question: str) -> Dict[str, str]:

        system_prompt = """
你是一个智能文本摘要助手。你的任务是将用户的输入压缩为最核心的“问题描述”或“意图标签”。

请严格遵守以下 **通用处理逻辑**：

1. **实体泛化 (Generalization)**
   - **目标**：将具体的专有名词替换为通用类别词。
   - **规则**：
     - 具体的产品名、项目名、软件名 -> 替换为“产品”、“服务”或“该业务”。
     - 具体的人名、地名、ID号 -> 替换为“用户”、“客户”或“对象”。
     - *示例*：“iPhone 15 无法充电” -> “设备无法充电”；“飞享套餐不含流量” -> “套餐不含流量”。

2. **数值脱敏 (Abstraction)**
   - **目标**：忽略具体的量级，只保留量级引发的状态。
   - **规则**：
     - 严禁保留具体的数字、金额、时间长度、版本号。
     - 将具体的数值差异概括为“异常”、“不符”、“错误”或“缺失”。
     - *示例*：“只有 66 分钟” -> “时长不足”；“扣了 50 元” -> “扣费异常”。

3. **去噪与聚焦 (Denoising)**
   - **目标**：去除所有非核心信息。
   - **规则**：
     - 删除客套话（“请帮忙”、“谢谢”、“麻烦看一下”）。
     - 删除背景描述（“我是老客户了”、“昨天刚办的”），除非背景是问题的核心原因。
     - 删除操作过程（“我点了设置，然后点了...”），直接描述结果（“设置无效”）。

4. **输出规范**
   - **格式**：直接输出摘要文本，不要包含“摘要：”等前缀。
   - **长度**：尽可能简短，建议 4-10 个字。
   - **语气**：客观陈述，不带情绪。

---
**通用示例 (Few-Shot):**
- 输入：13820034225 账单中全家享使用情况
  输出：账单中的产品服务情况查询
- 输入：15020899527 包月量
  输出：产品业务查询
- 输入：13800000000 用户的 5G 智享包:PRIV2021 不包含不限量服务
  输出：套餐不包含不限量服务
- 输入：为什么我的账户余额不足，明明充了 100 块
  输出：账户充值未到账
    """
        try:
            raw_text = await self.llm_client.invoke_text(system_prompt, question)
            minimal_question = raw_text.strip().strip('"').strip("'").strip()
            return {"minimal_question": minimal_question}
        except Exception:
            # 降级方案
            return {"minimal_question": ""}
