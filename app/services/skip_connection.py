from __future__ import annotations

import json
from typing import Any

import httpx
from langgraph.config import get_stream_writer
from loguru import logger

from app.core.tracing import request_id
from app.domain.names import NodeName as N
from app.domain.state import GraphState
from app.infrastructure.history_log import DEFAULT_HISTORY_LOG_URL, get_history_log

# 只允许恢复 GraphState 声明过的键，避免把 SSE 事件元数据（request_id / node_state /
# output / node_duration ...）当成状态字段回灌进图。键表从状态定义派生，不另抄一份。
_STATE_KEYS = frozenset(getattr(GraphState, "__annotations__", {}))
_EVENT_META_KEYS = frozenset({
    "type", "current_node", "node_state", "output", "request_id",
    "node_duration", "total_duration",
})


class SkipConnectionService:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        history_log_url: str = DEFAULT_HISTORY_LOG_URL,
    ) -> None:
        # 配置值由 AppContext 注入，模块内不读取全局 settings 单例
        self._client = client
        self._history_log_url = history_log_url
    # 1. 定义保护字段：这些字段即使在历史日志中存在，也绝不允许覆盖当前 State
    PROTECTED_KEYS = {
        "final_answer",
        "after_info_query",
        "show_attachment",
        "is_multi_api",
        "error",
        "node_durations",
        "total_duration",
        "history_id"
    }

    # 2. 定义白名单节点：只有这些节点的日志才会被用于状态恢复
    # 这确保了只恢复核心业务数据，忽略监控或调试信息
    ALLOWED_NODES = {
        N.ATTACHMENT_DATA_EXTRACT,
        N.PREPROCESS_QUERY,
        N.RAG_QUERY,
        N.CANDIDATE_SELECT,
        N.INFO_QUERY,
        N.QA_MATCH,
    }

    REWRITE_NODES = {
        N.ATTACHMENT_DATA_EXTRACT,
        N.PREPROCESS_QUERY,
        N.RAG_QUERY,
        N.CANDIDATE_SELECT,
        N.INFO_QUERY,
    }

    async def handle_historical_state(self, history_id: str) -> dict[str, Any]:
        """
        主入口：根据 history_id 恢复状态
        """
        writer = get_stream_writer()

        if "-" not in history_id:
            logger.warning("history_id 格式非法，跳过历史状态恢复: {}", history_id)
            return {}
        talkId, _ = history_id.split("-", maxsplit=1)
        # 3. 获取原始日志字符串
        raw_logs = await get_history_log(
            talkId, client=self._client, url=self._history_log_url
        )
        if not raw_logs:
            return {}

        try:
            log_entries = json.loads(raw_logs)
        except (json.JSONDecodeError, TypeError) as exc:
            logger.error("历史日志不是合法 JSON，跳过状态恢复: {}", exc)
            return {}
        if not isinstance(log_entries, list):
            logger.warning("历史日志顶层不是数组，跳过状态恢复")
            return {}

        update_dict: dict[str, Any] = {}

        for entry in log_entries:
            if not isinstance(entry, dict):
                continue

            # 校验 1: type 必须是 "logs"
            if entry.get("type") != "logs":
                continue

            # 校验 2: current_node 必须在白名单中
            current_node = entry.get("current_node")
            if current_node not in self.ALLOWED_NODES:
                continue

            # 需要重传的节点 logs：耗时归零、request_id 换成当前请求，
            # 且不修改原始 log_entries（事件副本发射）。
            if current_node in self.REWRITE_NODES:
                writer({
                    **entry,
                    "node_duration": 0,
                    "total_duration": 0,
                    "request_id": request_id(),
                })

            # --- 核心逻辑：按 GraphState 键白名单提取并合并状态 ---
            for key, value in entry.items():
                # 跳过事件元数据与保护字段
                if key in _EVENT_META_KEYS or key in self.PROTECTED_KEYS:
                    continue

                # 特殊映射：matched_qa → last_matched_qa
                if key == "matched_qa":
                    update_dict["last_matched_qa"] = value
                    continue

                # 只恢复状态定义里真实存在的键，防止 request_id / node_state 等污染状态
                if key not in _STATE_KEYS:
                    continue

                update_dict[key] = value

        return update_dict

