from __future__ import annotations

import json
from typing import Any, Dict

import httpx
from langgraph.config import get_stream_writer

from app.domain.names import NodeName as N
from app.infrastructure.history_log import DEFAULT_HISTORY_LOG_URL, get_history_log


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

    async def handle_historical_state(self, history_id: str) -> Dict[str, Any]:
        """
        主入口：根据 history_id 恢复状态
        """
        writer = get_stream_writer()

        talkId, _ = history_id.split("-", maxsplit=1)
        # 3. 获取原始日志字符串
        raw_logs = await get_history_log(
            talkId, client=self._client, url=self._history_log_url
        )
        if not raw_logs:
            return {}

        # 4. 解析 JSON 数组
        log_entries = json.loads(raw_logs)

        update_dict = {}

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

            # 将需要重传的节点logs中的"node_duration", "total_duration"置为0后返回
            if current_node in self.REWRITE_NODES:
                entry.update({"node_duration": 0, "total_duration": 0})
                writer(entry)

            # --- 核心逻辑：提取并合并状态 ---
            for key, value in entry.items():
                # 跳过元数据字段
                if key in ["type", "node_duration", "total_duration", "current_node"]:
                    continue

                # 特殊映射：matched_qa → last_matched_qa
                if key == "matched_qa":
                    update_dict["last_matched_qa"] = value
                    continue

                # 核心逻辑：保护字段检查
                if key in self.PROTECTED_KEYS:
                    continue

                # 更新状态字典
                update_dict[key] = value

        return update_dict

