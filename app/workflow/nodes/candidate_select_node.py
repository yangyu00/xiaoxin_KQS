import traceback
from typing import Dict

from app.core.config import config
from app.core.dependencies import (candidate_sel_service, candidate_add_service, rule_match_service,
                                   retrieved_add_service)
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from loguru import logger


@tracked_node(
    node_name="candidate_select",
    description="正在运行<初步拣选候选QA>节点",
    output_keys_to_emit=["candidate_qa", "final_answer", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def candidate_select(state: GraphState) -> Dict:
    try:
        # --- 0. 将 retrieved_qa 添加 基于 keywords 的备选 ---
        retrieved_qa_added_by_keyword = await retrieved_add_service.add_retrieved(
            user_query=state["original_question"],
            retrieved_qa=state["retrieved_qa"],

        )

        logger.info(f"retrieved_qa_added_by_keyword: {retrieved_qa_added_by_keyword}")

        # --- 1. 将 retrieved_qa 进行规则过滤 ---
        rule_filtered_qa = await rule_match_service.rule_match(
            user_query=state["original_question"],
            retrieved_qa=retrieved_qa_added_by_keyword,

        )

        logger.info(f"rule_filtered_qa: {rule_filtered_qa}")

        # --- 2.  向 rule_filtered_qa 中 添加 troubleshoot 主流程备选 ---
        fallback_added_qa = rule_filtered_qa
        # fallback_added_qa = await candidate_add_service.add_candidates(
        #     original_question=state["original_question"],
        #     qa_list=rule_filtered_qa
        #
        # )

        logger.info(f"fallback_added_qa: {fallback_added_qa}")

        # --- 3. 从fallback_added_qa中，根据 "过滤规则" 剔除 ---
        llm_candidates_after_del = await candidate_sel_service.del_candidates(
            state["original_question"],
            fallback_added_qa
        )

        logger.info(f"llm_candidates_after_del: {llm_candidates_after_del}")

        # --- 4. 从fallback_added_qa中，挑选出至多5个备选 ---
        llm_sel_candidates = await candidate_sel_service.select_candidates(
            state["original_question"],
            state["cleaned_question"],
            state["minimal_question"],
            llm_candidates_after_del
        )

        logger.info(f"llm_sel_candidates: {llm_sel_candidates}")

        return {
            "candidate_qa": llm_sel_candidates,
            "final_answer": None if llm_sel_candidates else "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
        }
    except Exception as e:
        return {
            "candidate_qa": [],
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": f"候选选择失败: {traceback.format_exc()}"
        }
