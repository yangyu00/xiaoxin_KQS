from app.core.messages import OUT_OF_SCOPE
from typing import List, Dict, Any, Optional
from datetime import datetime
from langgraph.config import get_stream_writer
from loguru import logger

from app.data_acquisition.party_interfaces.api_code_extend import get_api_code_extend
from app.data_acquisition.party_interfaces.nengkai.baoyuefei import rename_keys, convert_units


class AnswerGenerationService:
    """专门处理最终答案生成的服务，支持流式输出。"""

    def __init__(self, llm_client):
        self.llm_client = llm_client

    def _get_system_prompt(self, has_additional_info: bool = False, attachment_exists: bool = False) -> str:
        system_prompt = """
# Role 
你是一名智能客服辅助助手。你的任务是根据输入信息，生成一条**供前台客服人员直接使用**的回复。

# Input Data 
- 【用户问题】：用户的具体咨询。
"""
        if has_additional_info:
            system_prompt = system_prompt + """ 
- 【用户所传附件信息】：用户导入的和问题相关的附件信息。
"""
        system_prompt = system_prompt + """
- 【标准作业流程(SOP)】：可能包含判断逻辑、固定话术、操作步骤或数据展示要求。
- 【用户数据】：用户的实际业务数据（账单、状态、归属地等）。
- 【当前日期】：时间基准。

# Core Logic (核心处理逻辑)
分析输出SOP中要求输出的内容，不要过度展示数据。

# Output Rules (输出规范)
1. **请务必使用 Markdown 语法进行排版，以提升阅读体验。**
2. 如果SOP有输出数据需求，**输出的数据尽量以表格化的方式展示**
3. 除非明确的代码片段，否则尽量不要使用代码块（```）包裹。
"""
        if attachment_exists:
            system_prompt = system_prompt + """ 
4. 如果SOP有输出附件需求，**在回答的末尾要附加"见附件"**
"""
        system_prompt = system_prompt + """

# Final Instruction
现在，请根据上述逻辑，结合输入信息生成最终回复。
"""

        return system_prompt


    async def generate_answer(
            self,
            original_question: str,
            additional_info: Optional[str],
            matched_qa_list: List[Dict[str, Any]],
            retrieved_qa_list: List[Dict[str, Any]],
            final_answer: Optional[str],
            cached_phone: Optional[str],
    ) -> tuple[str, str, bool]:
        """
        主入口：协调数据并触发流式回答生成。

        返回完整字符串，并在内部通过 stream writer 发送事件。
        """
        # 若已存在 final_answer，直接返回
        if final_answer:
            self._emit_stream_event("answer_chunk", final_answer)
            return final_answer, "", False

        if not matched_qa_list or not retrieved_qa_list:
            fallback = OUT_OF_SCOPE
            self._emit_stream_event("answer_chunk", fallback)
            return fallback, "", False

        first_match = matched_qa_list[0]
        matched_index = first_match.get("matched_index")
        ref_info = first_match.get("ref_info", {})
        access_key = first_match.get("access_key")
        api_code = first_match.get("api_code", "未调用接口")
        api_code = "未调用接口" if not api_code else api_code
        cached_phone = "无缓存电话" if not cached_phone else cached_phone
        api_code_extend = await get_api_code_extend(api_code)

        writer = get_stream_writer()
        processing_event = {
            "type": "messages",
            "current_node": "answer_generation",
            "node_state": "processing",
            "output": f"知识ID: {access_key}, 查询接口: {api_code} {api_code_extend}, 缓存电话：{cached_phone}"
        }
        writer(processing_event)
        if matched_index is None:
            msg = OUT_OF_SCOPE
            self._emit_stream_event("answer_chunk", msg)
            return msg, "", False

        idx = matched_index - 1
        if not (0 <= idx < len(retrieved_qa_list)):
            msg = OUT_OF_SCOPE
            self._emit_stream_event("answer_chunk", msg)
            return msg, "", False

        original_answer = retrieved_qa_list[idx].get("answer", "").strip()
        if not original_answer:
            msg = OUT_OF_SCOPE
            self._emit_stream_event("answer_chunk", msg)
            return msg, "", False

        attachment_exists = retrieved_qa_list[idx].get("metadata", {}).get("attachment_exists", False)

        prompt_ref_info = ref_info
        # 特殊用户信息转化
        if "baoyuefei" in api_code:
            ref_info = convert_units(ref_info)
            new_ref_info = {}
            for index, item in enumerate(ref_info):
                new_ref_info[f'项目{index}'] = rename_keys(item)
            prompt_ref_info = new_ref_info

        # 执行回答的流式生成
        final_answer = await self.generate_final_response_streaming(
            question=original_question,
            additional_info=additional_info,
            logic_template=original_answer,
            ref_info=prompt_ref_info,
            attachment_exists=attachment_exists
        )

        # 需要在流式回答之后，传递进行前端绘制图标的数据
        if "YESY_ZJYEBD" in api_code:
            event = {
                "type": "formTable",
                "answerType": 2,
                "content": ref_info
            }
            writer(event)

        if "baoyuefei" in api_code:
            event = {
                "type": "formTable",
                "answerType": 3,
                "content": ref_info
            }
            writer(event)

        return final_answer, access_key, attachment_exists

    async def generate_final_response_streaming(
            self,
            question: str,
            additional_info: Optional[str],
            logic_template: str,
            ref_info: Dict[str, Any],
            attachment_exists: bool
    ) -> str:
        """使用 LLM 流式生成最终回复，并通过 stream writer 实时推送。"""
        current_date = datetime.now().strftime("%Y-%m-%d")

        system_prompt = self._get_system_prompt(has_additional_info=True if additional_info else False,
                                                attachment_exists=attachment_exists)

        if additional_info:
            user_input = (
                f"【用户问题】\n{question}\n\n"
                f"【用户所传附件信息】\n{additional_info}\n\n"
                f"【标准作业流程(SOP)】\n{logic_template}\n\n"
                f"【用户数据】\n{ref_info}\n\n"
                f"【当前日期】\n{current_date}"
            )
        else:
            user_input = (
                f"【用户问题】\n{question}\n\n"
                f"【标准作业流程(SOP)】\n{logic_template}\n\n"
                f"【用户数据】\n{ref_info}\n\n"
                f"【当前日期】\n{current_date}"
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_input}
        ]

        full_response = ""

        # 获取流写入器
        writer = get_stream_writer()

        # 使用底层 LLM 的流式接口；中途断流 / 首包失败时写详细错误日志后重抛，
        # 由 make_node 统一兜底，不改变原有失败行为。
        try:
            async for chunk in self.llm_client.llm.astream(messages):
                content = chunk.content or ""
                full_response += content
                # 推送事件：前端可监听 'answer_chunk' 类型
                self._emit_stream_event("answer_chunk", content, writer=writer)
        except Exception as exc:
            client = self.llm_client
            logger.opt(exception=exc).error(
                "LLM 流式生成失败 | 类型=astream | 模型={} | 端点={} | 已生成长度={}\n"
                "---- system_prompt ----\n{}\n"
                "---- user_input ----\n{}\n"
                "---- 已生成内容 ----\n{}\n"
                "---- 异常 ----\n{}: {}".format(
                    getattr(client, "_model", ""),
                    getattr(client, "_base_url", ""),
                    len(full_response),
                    system_prompt,
                    user_input,
                    full_response,
                    type(exc).__name__,
                    exc,
                )
            )
            raise

        return full_response

    @staticmethod
    def _emit_stream_event(
            event_type: str,
            content: str,
            writer=None
    ):
        """封装事件推送逻辑，便于统一管理流式输出。"""
        if writer is None:
            try:
                writer = get_stream_writer()
            except Exception:
                return  # 非流式环境，静默跳过

        event = {
            "type": event_type,
            "current_node": "answer_generation",
            "content": content
        }
        writer(event)
