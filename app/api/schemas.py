"""HTTP 层的数据契约。

对外字段 ``userId`` 经 ``Field(alias="userId")`` 映射，内部统一使用 ``user_id``。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class QuestionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    question: str
    history_id: str | None = None
    file_id_list: list[str] | None = None
    attachment: str | None = None
    create_time: str | None = None
    user_id: str | None = Field(default=None, alias="userId")
    region_num: str | None = None
    include_999: bool = True
    session_id: str | None = None


class SearchRequest(BaseModel):
    query: str = Field(..., description="搜索查询文本")
    region_num: str | None = Field(default=None, description="区域编号")
