"""提示词文本的唯一渲染实现。

普通分支（``answer_generation._get_system_prompt`` 的分段拼接）与 agent
分支（``agents/prompts.py`` 的 ``string.Template``）共用本模块的渲染动作；
模板文本与拼接分块一律留在原模块、逐字不改，两条链路向模型下发的内容一致
（由提示词字节快照测试锁定）。
"""
from __future__ import annotations

from string import Template
from typing import Any


def render_template(template: Template, **values: Any) -> str:
    """与 ``Template.safe_substitute`` 同语义：缺失占位符原样保留。"""
    return template.safe_substitute(**values)


def render_blocks(*blocks: str) -> str:
    """按原顺序拼接分块，等价于既有的逐段 ``+`` 累加。"""
    return "".join(blocks)
