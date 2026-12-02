from typing import TypedDict, List, Dict, Any, Optional


class GraphState(TypedDict):
    """LangGraph 状态定义"""
    history_id: Optional[str]
    file_id_list: Optional[List[str]]
    user_id: Optional[str]
    create_time: Optional[str]
    session_id: Optional[str]
    cached_phone: Optional[str]
    region_num: Optional[str]
    include_999: bool
    just_get_similar_qa: bool
    access_key: Optional[str]
    current_node: Optional[str]
    original_question: str
    additional_info: Optional[str]
    cleaned_question: str
    minimal_question: str
    extracted_info: Dict[str, Any]
    retrieved_qa: List[Dict[str, Any]]
    candidate_qa: List[Dict[str, Any]]
    matched_qa: List[Dict[str, Any]]
    last_matched_qa: List[Dict[str, Any]]
    needs_redirection: bool
    redirection_uri: Optional[str]
    needs_info_query: bool
    zc_query_parameter: Dict[str, Any]
    nk_query_parameter: Dict[str, Any]
    after_info_query: bool
    is_multi_api: bool
    final_answer: Optional[str]
    attachment_exists: bool
    show_attachment: bool
    error: Optional[str]
    node_durations: Dict[str, float]
    total_duration: float
