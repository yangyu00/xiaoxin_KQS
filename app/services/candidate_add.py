import json
from typing import List, Dict, Any
import httpx
from loguru import logger
from app.core.settings import settings
import re


class CandidateAddService:
    DB_LIST_URL = settings.TROUBLESHOOT_DB_URL

    async def add_candidates(
            self,
            original_question: str,
            qa_list: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        根据原始问题中的关键词，向 qa_list 中添加候选的故障排查方案。

        Args:
            original_question: 用户的原始提问
            qa_list: 现有的问答列表

        Returns:
            包含新增候选方案的 qa_list
        """

        # 1. 异步调用接口获取数据
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(self.DB_LIST_URL, timeout=10.0)

            if response.status_code != 200:
                logger.error(f"接口请求失败，状态码: {response.status_code}")
                return qa_list  # 接口异常时返回原列表，不中断主流程

            result = response.json()
            # 根据提供的 JSON 示例，code 为 200 表示成功
            if result.get("code") != 200:
                logger.error(f"接口业务错误: {result.get('message')}")
                return qa_list

            data_list = result.get("data", [])

        except Exception as e:
            logger.error(f"调用 db/list 接口时发生异常: {e}")
            return qa_list

        # 2. 遍历接口返回的数据
        for item in data_list:
            try:
                # 提取基础字段
                query = item.get("query", "")
                answer = item.get("answer", "")
                metadata_str = item.get("metadata", "{}")

                # 解析 metadata
                metadata_dict = json.loads(metadata_str)
                tags_str = metadata_dict.get("tags", "")
                process_id = metadata_dict.get("主流程编号", None)

                if not process_id:
                    continue  # 跳过没有主流程编号的数据

                # 处理 tags 字符串，分割成列表
                tags_list = re.split(r'[,，\s]+', tags_str)
                tags_list = [tag.strip() for tag in tags_list if tag.strip()]

                # 3. 关键词匹配逻辑
                if any(tag in original_question for tag in tags_list):
                    # 4. 构建候选对象
                    candidate = {
                        "index": int(process_id),
                        "access_key": None,
                        "question": query,
                        "answer": answer,
                        "metadata": {}  # 按要求留空
                    }

                    # 5. 添加到结果列表
                    qa_list.append(candidate)

            except (json.JSONDecodeError, ValueError) as e:
                logger.error(f"解析单条数据时出错: {e}")
                continue

        return qa_list
