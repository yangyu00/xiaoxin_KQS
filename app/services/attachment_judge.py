from typing import Optional


class AttachmentJudgeService:
    """附件展示判断服务：依据 attachment_exists 与最终回答判断是否展示附件。"""

    def __init__(self, llm_client):
        self.llm_client = llm_client

    async def attachment_judge(self, attachment_exists: bool, final_answer: Optional[str]) -> bool:
        if not attachment_exists:
            return False

        system_prompt = """你是一个智能助手流程的判断节点。你的任务是分析给定的“最终回答”，判断是否需要向用户展示更详细的附件内容。

判断标准：
1. 如果回答中明确提到“见附件”，必须展示。
2. 如果回答中未明确提到“展示附件”，则不需要展示。

请以严格的 JSON 格式输出，包含字段：
- should_show_attachment: (布尔值) 是否需要展示
        """

        user_prompt = f"""请分析以下回答内容：
回答内容：
\"\"\"
{final_answer}
\"\"\"
        """

        llm_result = await self.llm_client._invoke_json(
            system_prompt=system_prompt,
            user_input=user_prompt,
            fallback={
                "should_show_attachment": False
            }
        )

        return llm_result.get("should_show_attachment", False)
