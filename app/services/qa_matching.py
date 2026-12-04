from typing import List, Dict, Any, Tuple, Optional
from app.resources.general_knowledge import GK
from string import Template


class QAMatchingService:
    def __init__(self, llm_client):
        self.llm_client = llm_client

    async def match_qa(
            self,
            original_question: str,
            cleaned_question: str,
            minimal_question: str,
            retrieved_qa: List[Dict],
            candidate_qa: List[Dict]
    ) -> Dict[str, Any]:
        """
        核心 QA 匹配逻辑，与 workflow state 解耦。
        返回字典包含 matched_qa, needs_info_query, final_answer 等字段。
        """

        # 1. 收集所有候选答案中不重复的“通用知识”键
        common_knowledge_keys = set()
        for item in candidate_qa:
            idx = item["candidate_index"] - 1  # 转为0-based
            if 0 <= idx < len(retrieved_qa):
                qa = retrieved_qa[idx]
                ck_key = qa.get("metadata", {}).get("通用知识")
                if ck_key and ck_key in GK:
                    common_knowledge_keys.add(ck_key)

        # 2. 构建业务常识文本块
        common_knowledge_block = ""
        if common_knowledge_keys:
            business_context_parts = []
            for key in sorted(common_knowledge_keys):  # 排序以保证一致性
                business_context_parts.append(f"业务: **{key}**\n{GK[key].strip()}")
            common_knowledge_block = "\n\n".join(business_context_parts) + "\n\n"

        return await self._match_in_phase(
            original_question,
            cleaned_question,
            minimal_question,
            retrieved_qa,
            candidate_qa,
            common_knowledge_block
        )

    @staticmethod
    def _extract_redirection(qa: Dict) -> Tuple[bool, Optional[str]]:
        """从 QA 条目的 metadata 中提取跳转信息。

        Returns:
            (needs_redirection: bool, redirection_uri: Optional[str])
        """
        jump_target = qa.get("metadata", {}).get("跳转")
        if jump_target:
            return True, jump_target
        return False, None

    @staticmethod
    def _extract_multi_api(qa: Dict) -> bool:
        """从 QA 条目的 metadata 中提取跳转信息。

        Returns:
            (needs_redirection: bool, redirection_uri: Optional[str])
        """
        is_multi_api = qa.get("metadata", {}).get("多接口", None)
        if is_multi_api is not None:
            return True
        return False

    async def _select_best_match_from_candidates(
            self,
            original_question: str,
            cleaned_question: str,
            minimal_question: str,
            valid_candidates: List[Tuple[int, Dict]]
    ) -> Optional[int]:
        """
        Args:
            cleaned_question: 用户清洗后的问题
            valid_candidates: 候选项列表，每个元素含 (idx, qa)

        Returns:
            匹配结果字典
        """
        # LLM 择优
        selection_context = f"原始用户问题：{original_question}\n脱敏后用户问题：{cleaned_question}\n问题摘要：{minimal_question}\n\n候选答案：\n"
        for idx, qa in valid_candidates:
            short_ans = qa['answer'].replace('\n', ' ')[:10]
            selection_context += (
                f"选项{idx}:\n"
                f"- 问题: {qa['question']}\n"
                f"- 答案: {short_ans}...\n"
            )

        selection_prompt = """
你是一个严谨的问题匹配专家。以下是若干个候选问答对，它们都通过了初步规则筛选，与用户问题具有一定相关性。
请根据用户原始问题的 **核心意图、关键实体和具体场景**，从中选出 **最精准、最全面匹配** 的一个候选。

**核心决策逻辑（重要）：**
这是一个“相对最优”匹配任务。你需要在所有已列出的候选中，找出与用户问题契合度最高的那个。

**决策优先级（按顺序严格执行）：**

**第一优先级：实体与术语的精确复现**
- **检查项：** 用户问题中是否存在 **专有名词、型号、代码、错误信息、业务名称、技术术语** 等独特标识？
- **匹配规则：** 候选问题中若复现了这些独特标识（即使只有一个），其优先级 **显著高于** 仅使用通用词汇（如“产品”、“服务”、“功能”、“优惠”）的候选。
- **示例：** 若用户问题提及“ABC-123设备”、“ERR_404错误”、“XX套餐”，则包含这些具体词汇的候选优先级更高。

**第二优先级：问题结构与矛盾点的完整映射**
- **检查项：** 用户问题的 **主体（谁/什么）-> 矛盾（发生了什么）-> 结果（导致了什么）** 的完整链条。
- **匹配规则：** 候选问题若能 **完整映射** 用户问题的三层结构，则其优先级高于仅匹配其中一部分的候选。
- **示例：** 用户问题：“A功能无法使用，导致B业务中断”，应优先匹配“功能X无法使用导致Y业务中断”的候选，而非仅匹配“功能X无法使用”的候选。

**第三优先级：语义相似度与覆盖范围**
- **检查项：** 在前两优先级相同的情况下，比较候选问题对用户问题的 **语义覆盖广度** 和 **概念匹配精度**。
- **匹配规则：** 选择语义上更贴近、覆盖更全面的选项。

**强制执行规则：**
- **排他性选择：** 必须从候选列表中选择一个，不存在“无匹配”情况。
- **优先级不可跨越：** 第二优先级的候选 **永远不能超越** 第一优先级的候选，即使前者语义覆盖更广。

**输出格式严格为 JSON：**
{"selected_index": N}，其中 N 是候选答案中的选项序号。
**注意：你的输出必须是纯 JSON 字符串，不能有任何额外的文本、解释、换行、符号或注释。**
        """
        llm_selection = await self.llm_client._invoke_json(
            system_prompt=selection_prompt,
            user_input=selection_context,
            fallback={"selected_index": None}
        )
        selected_idx = llm_selection.get("selected_index")
        if isinstance(selected_idx, int):
            return selected_idx

        # 兜底
        return

    async def _match_in_phase(
            self,
            original_question: str,
            cleaned_question: str,
            minimal_question: str,
            retrieved_qa: List[Dict],
            candidate_qa: List[Dict],
            common_knowledge_block: str) -> Dict:

        # 构建候选 QA 文本用于 LLM 判断
        context = f"原始用户问题：{original_question}\n脱敏后用户问题：{cleaned_question}\n问题摘要：{minimal_question}\n\n候选答案：\n"
        for item in candidate_qa:
            context += f"选项{item['candidate_index']}:\nQ: {item['question']}\nA: {item['answer'][:10]}...\n\n"

        system_prompt_template = Template("""
你是一个智能问答匹配助手，请根据以下规则判断是否能从候选答案中**唯一确定**一个最匹配项：
【业务常识】
$common_knowledge_block

【判断规则】
1.唯一匹配的前提是：用户问题中必须显式包含某条候选“question”中独有的、具有强区分度的关键词、短语、错误信息、菜单名称、报错原文或完整句式，且该内容在其他候选的“question”中完全未出现或明显无关。
2.如果用户问题仅描述操作结果或笼统诉求（例如“无法操作”“功能用不了”“提示失败”“时间太久”“请协助处理”等），而未提供具体错误信息、系统提示、功能名称、限制条件或异常现象的明确描述，则即使多个候选涉及相似场景，也不得视为唯一匹配。
3.严禁通过语义推理、常识补全、因果推断或上下文联想来建立匹配关系。匹配必须基于用户问题与候选“question”之间的字面重合，而非逻辑可能性。例如：
  - 用户提到“时间太长无法操作” ≠ 自动对应“超过某期限需使用特定功能”；
  - 用户未提及“数据状态不一致”“订单与服务不符”等表述，则不能匹配描述此类异常的候选。
4.若在用户提供的原始文字中，两个或以上候选的“question”均无明确、独有的关键词支持，则判定为 ambiguous。
5.仅依据候选的“question”部分进行匹配判断，其“answer”内容不得作为匹配依据。

【特别说明】
- 用户问题中使用引号（“”）、方括号（[]）或冒号后紧跟的内容，通常代表系统返回的原始信息（如错误码、提示语、菜单名等），应优先匹配与其字面一致或高度特指的候选“question”。
- 禁止仅因多个候选属于同一主题领域就认为存在匹配；必须依赖用户问题中是否包含某候选“question”所特有的、可排除其他选项的具体字面信息。
- 若用户问题过于简略，缺乏足以指向某一特定场景的显式标识性内容（如错误码、功能名、限制条件、异常描述等），则一律视为 ambiguous。

【输出要求】
- 若能唯一确定：{"decision": "unique", "matched_index": N}（N 为选项编号）
- 否则：{"decision": "ambiguous"}

请仅返回上述 JSON 格式，不要任何额外文字或解释。
    """)
        common_knowledge_block = common_knowledge_block.strip() or "无相关业务常识。"
        system_prompt = system_prompt_template.substitute(
            common_knowledge_block=common_knowledge_block
        )
        llm_result = await self.llm_client._invoke_json(
            system_prompt=system_prompt,
            user_input=context,
            fallback={"decision": "ambiguous"}
        )

        matched_qa_list = []
        needs_info_query = False
        needs_redirection = False
        redirection_uri = None
        is_multi_api = False

        # 匹配到唯一一个
        if llm_result.get("decision") == "unique":
            matched_idx_1based = llm_result.get("matched_index")
            if isinstance(matched_idx_1based, int) and 1 <= matched_idx_1based <= len(retrieved_qa):
                actual_qa = retrieved_qa[matched_idx_1based - 1]
                matched_entry = {
                    "matched_index": matched_idx_1based,
                    "access_key": actual_qa.get("access_key", "")
                }
                # --- 检查是否需要跳转 ---
                needs_redirection, redirection_uri = self._extract_redirection(actual_qa)
                # --- 检查是否是多接口 ---
                is_multi_api = self._extract_multi_api(actual_qa)
                # 检查是否需要用户信息（看 metadata 是否有 '查询sql/接口'）
                if actual_qa.get("metadata", {}).get("查询sql/接口"):
                    needs_info_query = True

                matched_qa_list = [matched_entry]

            elif matched_idx_1based > 900:
                matched_qa_list = [{
                    "matched_index": matched_idx_1based,
                    "access_key": ""
                }]
            else:
                # 索引非法，视为 ambiguous
                pass

        # === 处理 ambiguous 或 unique 失败的情况 ===
        # 使用 _select_best_match_from_candidates 选出一个最匹配的
        if not matched_qa_list:
            # 构建 valid_candidates 形式的数据：[(idx_1based, qa), ...]
            valid_candidates = []
            for item in candidate_qa:
                idx_1based = item["candidate_index"]

                if idx_1based > 900:
                    # 直接构造 QA 对象，不依赖 retrieved_qa
                    qa_obj = {
                        "index": idx_1based,
                        "question": item.get("question", ""),
                        "answer": item.get("answer", ""),
                        "metadata": {}  # metadata 为空对象
                    }
                    valid_candidates.append((idx_1based, qa_obj))

                else:
                    idx0 = idx_1based - 1
                    if 0 <= idx0 < len(retrieved_qa):
                        qa = retrieved_qa[idx0]
                        valid_candidates.append((idx_1based, qa))

            if valid_candidates:
                selected_idx = await self._select_best_match_from_candidates(
                    original_question=original_question,
                    cleaned_question=cleaned_question,
                    minimal_question=minimal_question,
                    valid_candidates=valid_candidates
                )
                if isinstance(selected_idx, int) and 1 <= selected_idx <= len(retrieved_qa):
                    actual_qa = retrieved_qa[selected_idx - 1]
                    matched_qa_list = [{
                        "matched_index": selected_idx,
                        "access_key": actual_qa.get("access_key", "")
                    }]
                    # --- 检查是否需要跳转 ---
                    needs_redirection, redirection_uri = self._extract_redirection(actual_qa)
                    # --- 检查是否是多接口 ---
                    is_multi_api = self._extract_multi_api(actual_qa)
                    # 检查是否需要用户信息（看 metadata 是否有 '查询sql/接口'）
                    if actual_qa.get("metadata", {}).get("查询sql/接口"):
                        needs_info_query = True

                elif selected_idx > 900:
                    matched_qa_list = [{
                        "matched_index": selected_idx,
                        "access_key": ""
                    }]

        return {
            "matched_qa": matched_qa_list,
            "needs_info_query": needs_info_query,
            "needs_redirection": needs_redirection,
            "redirection_uri": redirection_uri,
            "is_multi_api": is_multi_api,
        }
