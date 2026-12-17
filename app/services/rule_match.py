from __future__ import annotations

import asyncio
import re
import time
from typing import TypedDict, Literal, List, Dict, Union

from loguru import logger

from app.data_acquisition.vector_retrieval.client import RAGService

# 「停止匹配」规则来自固定知识 ID，低频变动；缓存后不再每请求做一次串行 HTTP
SPEC_IDS = ("202607071721250166",)
SPEC_CACHE_TTL_SECONDS = 300.0


# 定义匹配项：可以是纯文本，也可以是正则
class MatchItem(TypedDict):
    type: Literal['text', 'regex']
    value: str


# 定义规则组：可以是 AND 关系，里面包含多个 MatchItem
class RuleGroup(TypedDict):
    type: Literal['and']
    keywords: List[MatchItem]


class RuleMatchService:
    def __init__(
        self,
        rag: RAGService | None = None,
        *,
        spec_cache_ttl: float = SPEC_CACHE_TTL_SECONDS,
    ) -> None:
        self._rag = rag
        self._spec_cache_ttl = max(0.0, float(spec_cache_ttl))
        self._spec_cache: tuple[float, str] | None = None
        self._spec_lock = asyncio.Lock()

    async def _stop_question(self) -> str:
        """取回并缓存固定知识 ID 对应的停止匹配规则文本。"""
        cached = self._spec_cache
        if cached and cached[0] > time.monotonic():
            return cached[1]

        async with self._spec_lock:
            cached = self._spec_cache
            if cached and cached[0] > time.monotonic():
                return cached[1]
            rag = self._rag or RAGService()
            try:
                qa_list = await rag.spec_query(ids=list(SPEC_IDS))
                question = str(qa_list[0].get("question", "")) if qa_list else ""
                logger.info("spec_query result for ids {}: {}", list(SPEC_IDS), qa_list)
            finally:
                if self._rag is None:
                    await rag.close()
            self._spec_cache = (time.monotonic() + self._spec_cache_ttl, question)
            return question

    def _parse_condition(self, condition_str):
        """
        解析规则字符串，优先识别 /*...*/ 标记的正则表达式
        """
        if not condition_str:
            return []

        result = []
        i = 0
        length = len(condition_str)

        # 缓冲区：用于累积普通文本字符
        current_text_buffer = ""

        def flush_text_buffer():
            """将缓冲区中的文本保存为 text 节点"""
            nonlocal current_text_buffer
            text = current_text_buffer.strip()
            if text:
                result.append({'type': 'text', 'value': text})
            current_text_buffer = ""

        while i < length:
            char = condition_str[i]
            # 预读下一个字符，防止越界
            next_char = condition_str[i + 1] if i + 1 < length else ""

            # 1. 优先处理正则表达式标记 /* ... */
            if char == '/' and next_char == '*':
                # 遇到 /*，先把前面累积的普通文本存起来
                flush_text_buffer()

                # 寻找结束标记 */
                end_idx = condition_str.find('*/', i + 2)
                if end_idx != -1:
                    # 提取 /* 和 */ 中间的内容
                    regex_content = condition_str[i + 2: end_idx]
                    result.append({
                        'type': 'regex',
                        'value': regex_content
                    })
                    # 指针直接跳过整个 /*...*/ 结构
                    i = end_idx + 2
                    continue
                else:
                    # 如果没有闭合的 */，视为普通文本处理（防止死循环）
                    current_text_buffer += char
                    i += 1
                    continue

            # 2. 处理组合逻辑 (...) -> 对应 type: 'and'
            if char == '(':
                flush_text_buffer()
                # 寻找对应的右括号，注意处理嵌套括号的情况
                depth = 1
                start_content = i + 1
                j = start_content
                while j < length and depth > 0:
                    if condition_str[j] == '(':
                        depth += 1
                    if condition_str[j] == ')':
                        depth -= 1
                    j += 1

                # 提取括号内的子字符串
                inner_content = condition_str[start_content:j - 1]
                # 递归调用自身解析括号内的内容
                and_group = self._parse_condition(inner_content)

                # 包装成 and 类型
                if and_group:
                    result.append({'type': 'and', 'keywords': and_group})

                i = j  # 指针跳过整个括号部分
                continue

            # 3. 处理分隔符 (逗号、顿号)
            if char in [',', '，', '、']:
                flush_text_buffer()
                i += 1
                continue

            # 4. 处理普通文本
            # 忽略右括号，因为它应该被上面的逻辑处理了
            if char != ')':
                current_text_buffer += char

            i += 1

        # 循环结束后，检查缓冲区是否还有剩余文本
        flush_text_buffer()

        return result

    def _clean_and_transform_text(self, text: str) -> str:
        """只处理普通文本：保留中英文数字并转大写"""
        if not text:
            return ""
        # 移除非中文、非字母、非数字的字符，保留 \s
        cleaned_text = re.sub(r'[^\u4e00-\u9fa5a-zA-Z0-9\s]', '', text)
        # 转大写（仅针对普通文本，正则不应该走这里）
        return cleaned_text.upper()

    def _check_match(self, text: str, rules: List[Union[Dict, None]]) -> bool:
        """
        核心匹配引擎。
        rules 现在是 [RuleGroup, MatchItem, MatchItem, ...] 的混合列表。
        """
        # 注意：这里假设只要匹配到列表中的任意一个规则（隐式的 OR）就算通过
        for rule in rules:
            if not rule:
                continue

            if rule['type'] == 'and':
                # AND 组：所有子项都必须匹配
                if all(self._match_single_item(kw, text) for kw in rule['keywords']):
                    return True
            elif rule.get('type') in ['text', 'regex']:
                # 这里直接匹配独立的项（相当于 OR 组里的一个元素）
                if self._match_single_item(rule, text):
                    return True
        return False

    def _match_single_item(self, item: Dict, text: str) -> bool:
        """匹配单个项"""
        if item['type'] == 'text':
            # 清洗用户输入文本进行匹配
            cleaned_text = self._clean_and_transform_text(text)
            return item['value'] in cleaned_text
        elif item['type'] == 'regex':
            # 直接使用原始正则匹配原始文本（或者根据需求决定是否清洗）
            # 这里假设 text 是原始用户查询
            return bool(re.search(item['value'], text))
        return False


    async def rule_match_with_reasons(
            self, retrieved_qa: List[Dict], user_query: str
    ) -> tuple[List[dict], List[str]]:
        """
        主匹配逻辑，并额外返回规则过滤阶段所有「被排除候选」的原因。

        重构后过程日志统一由调用方（workflow/handlers.py）写入 custom stream，
        这里只负责收集原因；每条原因写明排除类别与候选 q，文案按命中语义明确化。
        """
        rule_filtered_qa_1 = []
        rule_filtered_qa_2 = []
        # 规则过滤阶段各类「排除候选」的原因，供调用方输出过程日志
        rule_excluded_reasons: List[str] = []
        ############### 第一步，排除无意义的qa，一般情况下，就是q为“。。。”的qa ###############
        for item in retrieved_qa:
            matched_question = item.get("question", "")
            if self._clean_and_transform_text(matched_question):
                rule_filtered_qa_1.append(item)
            else:
                rule_excluded_reasons.append(
                    f"因问题清洗后为空（无意义）排除的候选q: {matched_question}"
                )

        ############### 第二步，通过 metadata 中 设置的匹配规则 进行过滤 ###############
        for item in rule_filtered_qa_1:
            if item['access_key'] in SPEC_IDS:
                rule_excluded_reasons.append(
                    f"因固定知识ID跳过规则排除的候选q: {item.get('question', '')}"
                )
                continue

            # 根据元数据中记录的规则过滤
            metadata = item.get("metadata", {})
            pass_condition_str = metadata.get("关键匹配", "")
            stop_condition_str = metadata.get("停止匹配", "")

            # 1. 如果未设置匹配规则，直接添加入候选
            if not pass_condition_str and not stop_condition_str:
                rule_filtered_qa_2.append(item)
                continue

            # 检查是否匹配
            is_pass = self._check_match(user_query, self._parse_condition(pass_condition_str))
            is_stop = self._check_match(user_query, self._parse_condition(stop_condition_str))

            # 2. 如果满足停止匹配规则，直接抛弃 (停止匹配为空时，is_stop=False，会进行下面关键匹配校验)
            if is_stop:
                rule_excluded_reasons.append(
                    f"因命中停止匹配规则排除的候选q: {item.get('question', '')}"
                )
                continue

            # 3. 如果关键匹配为空，添加入候选
            if not pass_condition_str:
                rule_filtered_qa_2.append(item)

            # 4. 如果关键匹配不为空，且通过验证时，添加入候选，否则不加入候选
            # 意味着，如果设置了"关键匹配"，问题中必须出现"关键匹配"覆盖的关键词
            if pass_condition_str and is_pass:
                rule_filtered_qa_2.append(item)
            elif pass_condition_str:
                rule_excluded_reasons.append(
                    f"因未命中关键匹配规则排除的候选q: {item.get('question', '')}"
                )

        return rule_filtered_qa_2, rule_excluded_reasons

    async def rule_match(self, retrieved_qa: List[Dict], user_query: str) -> List[dict]:
        """主匹配逻辑；保持原有返回类型，兼容既有调用方。"""
        filtered, _ = await self.rule_match_with_reasons(retrieved_qa, user_query)
        return filtered

    async def is_spec_answer(self, user_query: str) -> bool:
        """判断是否命中固定知识 ID 的停止匹配规则（规则带 TTL 缓存）。"""
        try:
            stop_question = await self._stop_question()
            if stop_question:
                is_stop = self._check_match(user_query, self._parse_condition(stop_question))
                logger.info(
                    "User query '{}' matched stop rule '{}': {}",
                    user_query, stop_question, is_stop,
                )
                return is_stop
        except Exception as exc:  # noqa: BLE001 - 规则查询失败按「非特殊答案」降级
            logger.exception("Error in is_spec_answer: {}", exc)
        return False
