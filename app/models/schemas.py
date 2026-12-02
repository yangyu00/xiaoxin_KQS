from pydantic import BaseModel
from typing import List, Dict, Any, Optional
from datetime import datetime


class QuestionInput(BaseModel):
    """用户问题输入"""
    question: str
    session_id: Optional[str] = None


class QAEntry(BaseModel):
    """知识库QA条目"""
    question: str
    answer: str
    metadata: Dict[str, Any]
    similarity: float


class UserInfo(BaseModel):
    """用户信息"""
    session_id: str
    profile: Dict[str, Any]
    created_at: datetime

