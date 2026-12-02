from typing import List, Dict, Any, Tuple, Optional
from app.core.general_knowledge import GK
from string import Template


class StuffMatchedQAService:

    def filter_candidate_qa(self, last_matched_qa, candidate_qa):
        """
        从 candidate_qa 中去除与 last_matched_qa 中 matched_index 相同的项。

        :param last_matched_qa: 包含已匹配信息的列表（最多一个对象）
        :param candidate_qa: 候选问答列表
        :return: 过滤后的新 candidate_qa 列表
        """
        # 1. 安全提取 matched_index，如果 matched_qa 为空则设为 None
        matched_index = last_matched_qa[0].get("matched_index") if last_matched_qa else None

        # 2. 如果 matched_index 为 None，直接返回原列表的副本（避免修改原数据）
        if matched_index is None:
            return list(candidate_qa)

        # 3. 使用列表推导式过滤掉 candidate_index 等于 matched_index 的项
        new_candidate_qa = [
            item for item in candidate_qa
            if item.get("candidate_index") != matched_index
        ]

        return new_candidate_qa

    async def stuff_matched_qa(
            self,
            retrieved_qa: List[Dict],
            candidate_qa: List[Dict],
            last_matched_qa: List[Dict],
            history_id: str
    ) -> Dict[str, Any]:

        candidate_qa = self.filter_candidate_qa(last_matched_qa, candidate_qa)

        _, candidate_order = history_id.split("-", maxsplit=1)
        if int(candidate_order) >= len(candidate_qa):
            return {
                "error": "candidate_order 超过界限",
                "final_answer": "快捷询问出现问题，您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。"
            }
        matched_idx_1based = candidate_qa[int(candidate_order)].get("candidate_index", 0)

        needs_info_query = False
        needs_redirection = False
        redirection_uri = None
        is_multi_api = False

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
            return {
                "error": "matched_idx_1based 超过界限",
                "final_answer": "快捷询问出现问题，您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。"
            }

        return {
            "matched_qa": matched_qa_list,
            "needs_info_query": needs_info_query,
            "needs_redirection": needs_redirection,
            "redirection_uri": redirection_uri,
            "is_multi_api": is_multi_api,
        }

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
