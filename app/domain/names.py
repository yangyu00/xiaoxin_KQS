"""工作流节点标识的唯一来源。

``StrEnum`` 成员与 ``str`` 值完全等价（值、``hash``、字典键、JSON 序列化
均一致），因此节点注册表、路由表、事件里的 ``current_node`` 与白名单节点集
可以共用这一份常量，而对外输出的字符串一个字节都不变。

放在 ``domain``：节点名属于领域概念，被 workflow / services / agents / api
各层引用，不引入任何反向依赖。
"""
from __future__ import annotations

from enum import StrEnum


class NodeName(StrEnum):
    SKIP_CONNECTION = "skip_connection"
    STUFF_MATCHED_QA = "stuff_matched_qa"
    IS_SPEC_ANSWER = "is_spec_answer"
    ATTACHMENT_DATA_EXTRACT = "attachment_data_extract"
    PREPROCESS_QUERY = "preprocess_query"
    RAG_QUERY = "rag_query"
    CANDIDATE_SELECT = "candidate_select"
    GET_SIMILAR_QA = "get_similar_qa"
    QA_MATCH = "qa_match"
    INFO_QUERY = "info_query"
    REDIRECTION = "redirection"
    ANSWER_GENERATION = "answer_generation"
    ATTACHMENT_JUDGE = "attachment_judge"
    MULTI_API = "multi_api"
