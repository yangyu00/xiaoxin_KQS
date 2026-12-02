import re
from typing import TypedDict, Literal, List, Dict, Union

from loguru import logger

from app.services.rag_service import RAGService


# 定义匹配项：可以是纯文本，也可以是正则
class MatchItem(TypedDict):
    type: Literal['text', 'regex']
    value: str


# 定义规则组：可以是 AND 关系，里面包含多个 MatchItem
class RuleGroup(TypedDict):
    type: Literal['and']
    keywords: List[MatchItem]


class RuleMatchService:

    def _build_access_key_map(self, retrieved_qa: List[Dict]) -> Dict[int, str]:
        access_key_map = {}
        for item in retrieved_qa:
            idx = item.get("index")
            if isinstance(idx, int):
                access_key_map[idx] = item.get("access_key", "")
        return access_key_map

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

            # ==========================================
            # 1. 优先处理正则表达式标记 /* ... */
            # ==========================================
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

            # ==========================================
            # 2. 处理组合逻辑 (...) -> 对应 type: 'and'
            # ==========================================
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

            # ==========================================
            # 3. 处理分隔符 (逗号、顿号)
            # ==========================================
            if char in [',', '，', '、']:
                flush_text_buffer()
                i += 1
                continue

            # ==========================================
            # 4. 处理普通文本
            # ==========================================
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

    @staticmethod
    def _contains_chinese_or_english(text: str) -> bool:
        """
        判断字符串中是否包含中文或英文字符。
        若包含中英文则为 True；若只有数字、标点符号等则为 False。
        """
        if not isinstance(text, str):
            return False

        # 匹配中文字符（Unicode 范围：\u4e00-\u9fff）
        chinese_pattern = re.compile(r'[\u4e00-\u9fff]')
        # 匹配英文字符（大小写）
        english_pattern = re.compile(r'[a-zA-Z]')

        if chinese_pattern.search(text) or english_pattern.search(text):
            return True
        return False

    async def rule_match(self, retrieved_qa: List[Dict], user_query: str) -> List[dict]:
        """
        主匹配逻辑
        """
        rule_filtered_qa_1 = []
        rule_filtered_qa_2 = []
        rule_filtered_qa_3 = []
        ############### 第一步，排除无意义的qa，一般情况下，就是q为“。。。”的qa ###############
        for item in retrieved_qa:
            matched_question = item.get("question", "")
            if self._clean_and_transform_text(matched_question):
                rule_filtered_qa_1.append(item)

        ############### 第二步，通过 metadata 中 设置的匹配规则 进行过滤 ###############
        for item in rule_filtered_qa_1:
            if item['access_key'] in ["202607071721250166"]:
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
                continue

            # 3. 如果关键匹配为空，添加入候选
            if not pass_condition_str:
                rule_filtered_qa_2.append(item)

            # 4. 如果关键匹配不为空，且通过验证时，添加入候选，否则不加入候选
            # 意味着，如果设置了"关键匹配"，问题中必须出现"关键匹配"覆盖的关键词
            if pass_condition_str and is_pass:
                rule_filtered_qa_2.append(item)

        ############### 第三步，为支持排障主流程, 增加的逻辑 ###############
        for item in rule_filtered_qa_2:
            if 900 < int(item['access_key']) < 1000:
                continue

            rule_filtered_qa_3.append(item)

        return rule_filtered_qa_3

    async def is_spec_answer(self, user_query: str) -> bool:
        # 1. 定义要查询的特定知识ID
        spec_ids = ["202607071721250166"]
        # 里面添加的一条匹配 (/*(?=.*(?<!\d)(543|541)\d{10}(?!\d))*/, /*^(?!.*(?<!\d)1[3-9]\d{9}(?!\d))*/)

        # 2. 实例化 RAG 服务客户端
        rag_service = RAGService()

        try:
            # 3. 调用 spec_query 查询指定 ID 的知识信息
            qa_list = await rag_service.spec_query(ids=spec_ids)

            # 4. 记录日志
            logger.info(f"spec_query result for ids {spec_ids}: {qa_list}")

            # 5. 如果查询到结果，获取其问题文本作为停止匹配规则
            if qa_list:
                # 假设只查询一个ID，取列表第一个元素
                stop_question = qa_list[0].get("question", "")

                if stop_question:
                    # 6. 将问题文本作为停止匹配规则进行解析
                    stop_rules = self._parse_condition(stop_question)

                    # 7. 判断用户查询是否匹配该停止规则
                    # 注意：_check_match 内部会处理文本清洗，所以这里可以直接传入原始 user_query
                    is_stop = self._check_match(user_query, stop_rules)

                    logger.info(f"User query '{user_query}' matched stop rule '{stop_question}': {is_stop}")
                    return is_stop

        except Exception as e:
            logger.exception(f"Error in is_spec_answer: {e}")
        finally:
            # 8. 关闭客户端连接
            await rag_service.close()

        # 如果查询失败或没有匹配到规则，返回 False
        return False
