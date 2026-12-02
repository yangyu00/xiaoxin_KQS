import time
from functools import wraps
from typing import Callable, Dict, List, Optional, Awaitable
from langgraph.config import get_stream_writer
from app.workflow.state import GraphState
from loguru import logger


def _handle_duplicate_node_name_simple(node_name: str, existing_durations: dict, current_duration: float):
    """简化版：仅支持 A~Z（最多26次重复，共27次执行）"""
    base_key = node_name
    # 检查是否存在原始 key
    if base_key in existing_durations:
        # 第二次执行：重命名原始为 _A，当前为 _B
        new_durations = dict(existing_durations)
        val = new_durations.pop(base_key)
        new_durations[f"{base_key}_A"] = val
        current_key = f"{base_key}_B"
        new_durations[current_key] = current_duration
        return new_durations, current_key

    # 否则，查找已有的后缀
    existing_suffixes = set()
    for key in existing_durations:
        if key.startswith(f"{base_key}_") and len(key) == len(base_key) + 2:
            suffix = key[-1]
            if suffix.isupper() and 'A' <= suffix <= 'Z':
                existing_suffixes.add(suffix)

    if not existing_suffixes:
        new_durations = {**existing_durations, base_key: current_duration}
        return new_durations, base_key

    all_letters = [chr(ord('A') + i) for i in range(26)]
    for letter in all_letters:
        if letter not in existing_suffixes:
            current_key = f"{base_key}_{letter}"
            new_durations = {**existing_durations, current_key: current_duration}
            return new_durations, current_key

    raise RuntimeError(f"Too many duplicates for node '{node_name}' (max 26 allowed)")


def tracked_node(
        node_name: str,
        description: str,
        output_keys_to_emit: Optional[List[str]] = None,
        debug: bool = False
):
    """
    装饰器：记录节点耗时 + 流式发送 processing / result 事件。

    在 result 事件中始终包含：
        - type: "logs"
        - current_node: node_name
        - node_durations: {node_name: duration}
        - total_duration: float

    并可选叠加 output_keys_to_emit 指定的其他字段。
    """

    def decorator(node_func: Callable[[GraphState], Awaitable[Dict]]):
        @wraps(node_func)
        async def wrapper(state: GraphState) -> Dict:
            if debug:
                writer = logger.debug
            else:
                writer = get_stream_writer()

            if description:
                # 发送 processing 事件
                processing_event = {
                    "type": "messages",
                    "current_node": node_name,
                    "node_state": "processing",
                    "output": description
                }
                writer(processing_event)

            # 执行节点逻辑并计时
            start_time = time.time()
            try:
                result = await node_func(state)
            finally:
                end_time = time.time()
                duration = end_time - start_time

            # 更新 timing 信息（用于返回给 state）
            existing_durations = state.get("node_durations") or {}
            new_durations, current_key = _handle_duplicate_node_name_simple(
                node_name, existing_durations, duration
            )
            total_duration = (state.get("total_duration") or 0.0) + duration

            full_result = {
                "current_node": node_name,
                **result,
                "node_durations": new_durations,
                "total_duration": total_duration,
            }

            # === 构造要流式输出的 result 事件 ===
            # 固定字段（必须包含）
            base_log_fields = {
                "type": "logs",
                "current_node": node_name,
                "node_duration":  duration,
                "total_duration": total_duration,
            }

            # 可选叠加用户指定的字段（来自 full_result）
            if output_keys_to_emit is not None:
                extra_fields = {
                    k: v for k, v in full_result.items()
                    if k in output_keys_to_emit
                }
            else:
                extra_fields = {}

            # 合并：固定字段优先，extra_fields 补充（不会覆盖固定字段）
            result_event = {**base_log_fields, **extra_fields}

            # 发送 result 事件
            writer(result_event)

            return full_result

        return wrapper

    return decorator
