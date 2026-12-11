import asyncio
from typing import List, Dict, Any


# 结构化输出契约：模型必须返回候选数组，元素含整数索引与理由。
# 校验失败由 LLMService 做内容级重试，耗尽后走调用方既有的空结果兜底。
_CANDIDATE_SELECTION_SCHEMA: Dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["candidate_index"],
        "properties": {
            "candidate_index": {"type": "integer"},
            "reason": {"type": "string"},
        },
    },
}


_DEL_CANDIDATES_PROMPT = """
你是一个规则判断助手。你的任务是根据给定的“过滤规则”，来判断是否应该保留“匹配到的问答对”。

请综合考虑“用户问题”和“匹配到的问答对”的内容，依据“过滤规则”的描述做出决策。
如果规则表明应该保留该问答对，则 retain 为 1，否则为 0。

请仅返回一个合法的 JSON 对象，格式如下：
{"retain": 1, "reason": "描述判断依据"}
其中 retain 为 1 表示保留，0 表示排除。不要包含任何额外文本或 markdown。

注意：过滤规则一般只针对"实际用户问题", 与"匹配到的问答对"中的"问题"无关
"""


class CandidateSelectionService:
    """从检索结果中选择最多5个候选QA，并给出理由。"""

    def __init__(self, llm_client, max_concurrency: int = 8):
        self.llm_client = llm_client
        # 并发上限：候选较多时避免一次性打满上游 LLM 的并发/RPM 额度。
        # 可按部署方额度调整构造参数，默认 8。
        self._llm_semaphore = asyncio.Semaphore(max_concurrency)

    async def _judge_retain(self, llm_input: str) -> Any:
        async with self._llm_semaphore:
            return await self.llm_client.invoke_json(
                system_prompt=_DEL_CANDIDATES_PROMPT,
                user_input=llm_input,
            )

    async def del_candidates(
            self, original_question: str, qa_list: List[Dict[str, Any]]
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        根据 metadata 中的“过滤规则”筛选 qa_list。
        返回 (保留条目, 过滤判断依据列表)，由调用方决定如何输出过程日志。

        各条目的判断互不依赖，统一 gather 并发执行；LLM 出错时按原语义保留条目，
        但异常 / 结构异常同样写入判断依据，避免「过滤结果」里查不到静默分支。
        """
        # 默认全部保留，只有“有过滤规则且 LLM 判定排除”的条目才会被置为 False
        keep = [True] * len(qa_list)
        pending: list[tuple[int, Any]] = []
        # 逐条记录「过滤规则」的 LLM 判断依据（含 retain / reason / q）
        filtered_reasons: List[Dict[str, Any]] = []

        for position, item in enumerate(qa_list):
            filter_rule = item.get("metadata", {}).get("过滤规则")

            # 如果没有“过滤规则”，直接保留
            if not filter_rule:
                continue

            q = item.get('question', '')
            a = item.get('answer', '')
            a = a[:10] + "..." if len(a) > 10 else a

            qa_text = f"问题: {q}\n答案: {a}"
            llm_input = (
                f"实际用户问题：{original_question}\n\n"
                f"过滤规则：{filter_rule}\n\n匹配到的问答对：\n{qa_text}"
            )
            pending.append((position, self._judge_retain(llm_input)))

        if pending:
            results = await asyncio.gather(
                *(task for _, task in pending), return_exceptions=True
            )
            for (position, _), result in zip(pending, results):
                q = qa_list[position].get("question", "")
                if isinstance(result, BaseException):
                    # 调用 LLM 出错，为了安全起见仍保留；但把降级依据记下来。
                    filtered_reasons.append({
                        "retain": 1,
                        "reason": f"过滤规则判断异常（{type(result).__name__}），保守保留",
                        "q": q,
                    })
                    continue
                if isinstance(result, dict):
                    reason_entry = dict(result)
                    reason_entry["q"] = q
                    filtered_reasons.append(reason_entry)
                    if str(result.get("retain")) == "1":
                        continue
                else:
                    # 非 dict 结果按原语义排除，补上排除依据。
                    filtered_reasons.append({
                        "retain": 0,
                        "reason": f"过滤规则返回结构异常（{type(result).__name__}），按排除处理",
                        "q": q,
                    })
                keep[position] = False

        return [item for item, ok in zip(qa_list, keep) if ok], filtered_reasons

    async def select_candidates_with_reasons(
            self,
            original_question: str,
            cleaned_question: str,
            minimal_question: str,
            qa_list: List[Dict[str, Any]]
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        """
        LLM 择优，并返回候选被丢弃 / 被截断的原因与选中理由汇总。

        选中条目里的 reason 已随节点 logs 事件的 candidate_qa 字段结构化输出，
        这里再补一条可读汇总，并补齐此前完全静默的丢弃与截断分支。
        """
        reasons: List[str] = []
        # 构造上下文
        context = f"原始用户问题：{original_question}\n脱敏后用户问题：{cleaned_question}\n问题摘要：{minimal_question}\n\n候选 QA 对:\n"

        # 构建索引到内容的映射，便于后续快速查找
        index_to_qa = {}

        for item in qa_list:
            idx = item["index"]
            index_to_qa[idx] = {
                "question": item.get("question", ""),
                "answer": item.get("answer", "")
            }
            # 用于日志和上下文显示
            q = item["question"]
            a = item["answer"][:10] + "..." if len(item["answer"]) > 10 else item["answer"]
            context += f"索引 {idx}. Q: {q}\nA: {a}\n\n"

        system_prompt = """
你是一个智能筛选助手，任务是从一组候选问答对中选出最多5个最具代表性的条目，用于全面支持对用户问题的理解与解决。

选择时请遵循以下原则：
1. **优先选择与用户问题在语义和意图上高度一致的条目**；
2. **在保证相关性的前提下，尽量覆盖不同的问题成因、处理方式或异常类型**（例如：系统状态不一致、操作流程限制、数据重复、权限或配置问题等）；
3. 每个选中的条目必须包含其原始索引（candidate_index）和简明的选择理由（reason）；
4. 若存在多个符合条件的候选，应选满5个，不要因追求简洁而遗漏有效覆盖。

仅返回一个合法的 JSON 数组，格式如下：
[{"candidate_index": 1, "reason": "描述匹配原因"}, ...]
不要包含任何额外文本、解释或 markdown。
"""

        result = await self.llm_client.invoke_json(
            system_prompt=system_prompt,
            user_input=context,
            schema=_CANDIDATE_SELECTION_SCHEMA,
        )

        if not isinstance(result, list):
            reasons.append("候选择优：LLM 返回非列表，未选出任何候选")
            return [], reasons

        filtered = []
        # 用于存储已处理的索引，避免重复添加
        added_indices = set()

        for pos, item in enumerate(result):
            if not isinstance(item, dict):
                reasons.append("候选择优：因返回项非字典排除该候选")
                continue

            candidate_idx = item.get("candidate_index")
            if candidate_idx is None:
                reasons.append("候选择优：因缺少 candidate_index 排除该候选")
                continue
            # 确保索引存在且未被添加过
            if candidate_idx in added_indices:
                reasons.append(f"候选择优：因索引重复排除的候选 index={candidate_idx}")
                continue

            # 转换为整数进行判断
            try:
                idx_val = int(candidate_idx)
            except (ValueError, TypeError):
                reasons.append(f"候选择优：因索引非整数排除的候选 index={candidate_idx}")
                continue

            # 构建基础条目
            filtered_entry = {
                "candidate_index": idx_val,
                "reason": str(item.get("reason", ""))
            }

            qa_data = index_to_qa.get(idx_val, {})
            # 确保补充的数据不为空
            if "question" in qa_data:
                filtered_entry.update({
                    "question": qa_data.get("question", ""),
                    "answer": qa_data.get("answer", "")
                })
            else:
                reasons.append(
                    f"候选择优：因映射不到 retrieved_qa 排除的候选 index={idx_val}"
                )
                continue

            filtered.append(filtered_entry)
            added_indices.add(idx_val)

            # 如果已经达到5个，跳出循环
            if len(filtered) >= 5:
                rest = result[pos + 1:]
                dropped = len(rest)
                if dropped:
                    rest_idx = [
                        r.get("candidate_index") for r in rest
                        if isinstance(r, dict)
                    ]
                    reasons.append(
                        f"候选择优：因已达最多5个截断排除的候选 {dropped} 项"
                        f"（index={rest_idx}）"
                    )
                break

        if filtered:
            summary = "; ".join(
                f"{e['candidate_index']}({e['reason']})" for e in filtered
            )
            reasons.append(f"候选择优结果：保留 {len(filtered)} 条 -> {summary}")
        else:
            reasons.append("候选择优结果：未保留任何候选")

        return filtered, reasons

    async def select_candidates(
            self,
            original_question: str,
            cleaned_question: str,
            minimal_question: str,
            qa_list: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """LLM 择优；保持原有签名与返回类型，兼容既有调用方。"""
        filtered, _ = await self.select_candidates_with_reasons(
            original_question, cleaned_question, minimal_question, qa_list
        )
        return filtered
