from typing import List, Dict
from langgraph.config import get_stream_writer

from app.data_acquisition.vector_retrieval.models import SearchResultItem


class GetSimilarQAService:
    async def get_similar_qa(
            self, retrieved_qa: List[Dict], candidate_qa: List[Dict],
    ):
        writer = get_stream_writer()

        # 1. 将 retrieved_qa 转换为以 index 为键的字典，便于快速查找
        retrieved_qa_map = {item['index']: item for item in retrieved_qa}

        search_results = []

        # 2. 遍历 candidate_qa，它决定了最终结果的顺序和内容
        for candidate in candidate_qa:
            candidate_index = candidate['candidate_index']

            # 3. 根据 candidate_index 的值确定 id 和其他字段的来源
            if candidate_index < 900:
                # 如果小于 900，id 需要从 retrieved_qa 中查找 access_key
                retrieved_item = retrieved_qa_map.get(candidate_index)
                if retrieved_item:
                    item_id = retrieved_item['access_key']
                else:
                    # 如果在 retrieved_qa 中未找到对应项，可以跳过或记录日志
                    # 这里选择跳过，不添加到结果中
                    continue
            else:
                # 如果大于等于 900，id 就是 candidate_index 本身
                item_id = str(candidate_index)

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
