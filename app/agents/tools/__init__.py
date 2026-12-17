"""Executor Agent 的工具清单：显式列表，无注册表、无 import 副作用。"""
from app.agents.tools.get_knowledge import get_knowledge
from app.agents.tools.get_nengkai_info import get_nengkai_info
from app.agents.tools.get_zhice_info import get_zhice_info
from app.agents.tools.invoke_agent import invoke_agent

TOOLS = [get_knowledge, get_nengkai_info, get_zhice_info, invoke_agent]

__all__ = ["TOOLS", "get_knowledge", "get_nengkai_info", "get_zhice_info", "invoke_agent"]
