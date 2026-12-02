from app.core.config import config
from app.utils.tracked_node import tracked_node
from app.workflow.state import GraphState
from app.core.dependencies import rag_service
from typing import Dict


@tracked_node(
    node_name="rag_query",
    description="正在运行<RAG查询>节点",
    output_keys_to_emit=["retrieved_qa", "final_answer", "error"],
    debug=False if config.API_OP_MODE == "prod" else True,
)
async def rag_query(state: GraphState) -> Dict:
    """
    RAG查询节点
    """
    try:
        retrieved_qa = await rag_service.query(state["cleaned_question"], state["minimal_question"],
                                               state["region_num"], state["include_999"])
        return {
            "retrieved_qa": retrieved_qa,
            "final_answer": None if retrieved_qa else "对不起，未在数据库中找到相似内容，无法回答您的问题，抱歉",
        }
    except Exception as e:
        return {
            "retrieved_qa": [],
            "final_answer": "非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。",
            "error": f"RAG查询失败: {str(e)}"
        }
