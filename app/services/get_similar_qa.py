from typing import List, Dict
from langgraph.config import get_stream_writer

from app.data_acquisition.vector_retrieval.models import SearchResultItem


class GetSimilarQAService:
    async def get_similar_qa(
            self, retrieved_qa: List[Dict], candidate_qa: List[Dict],
    ) -> List[str]:
        """组装相似 QA 事件，并返回组装过程中被跳过候选的原因。

        返回值交给调用方（workflow/handlers.py）统一输出过程日志；
        事件本身仍由本服务写入 custom stream，保持原有行为。
        """
        writer = get_stream_writer()
        skip_reasons: List[str] = []

        # 1. 将 retrieved_qa 转换为以 index 为键的字典，便于快速查找
        retrieved_qa_map = {item['index']: item for item in retrieved_qa}

        search_results = []

        # 2. 遍历 candidate_qa，它决定了最终结果的顺序和内容
        for candidate in candidate_qa:
            candidate_index = candidate['candidate_index']

            # 3. id 从 retrieved_qa 中按 candidate_index 查找对应的 access_key
            retrieved_item = retrieved_qa_map.get(candidate_index)
            if retrieved_item:
                item_id = retrieved_item['access_key']
            else:
                # 原实现在此静默跳过；保留跳过行为，把原因交出去，
                # 便于解释 /getSimilarQA 的 total 为何少于候选数。
                skip_reasons.append(
                    f"相似QA组装：因 candidate_index={candidate_index} "
                    f"在 retrieved_qa 中未找到对应项，跳过该候选"
                )
                continue

            # 4. 组装 SearchResultItem
            # text 和 content 始终来自 candidate_qa
            search_result_item = SearchResultItem(
                id=item_id,
                file_id="",
                file_path="",
                text=candidate['question'],
                content=candidate['answer'],
                metadata={},  # metadata 设置为空字典
                similarity_score=0.0,
                distance=0.0,
                source=""
            )
            search_results.append(search_result_item)

        # 5. 组装最终的事件
        processing_event = {
            "type": "get_similar_qa",
            "search_results": search_results
        }

        # 6. 写入事件
        writer(processing_event)
        return skip_reasons
