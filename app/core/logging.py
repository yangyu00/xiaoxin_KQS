"""日志配置：与业务代码解耦，入口层只需调用一次 ``configure_logging``。

所有 loguru 记录由 patcher 自动附带当前协程的 request_id，业务代码无需传参。
"""
from __future__ import annotations

import sys

from fastapi import Request
from loguru import logger

from app.core.tracing import bind_request_id, clear_request_id, request_id

_LOG_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[request_id]}</cyan> | "
    "<cyan>{name}:{line}</cyan> - <level>{message}</level>"
)


def configure_logging(*, log_to_file: bool = True, file_level: str = "INFO") -> None:
    logger.remove()
    # patcher 对每条记录生效，包括第三方库通过 loguru 打出的日志
    logger.configure(
        patcher=lambda record: record["extra"].__setitem__("request_id", request_id())
    )
    logger.add(sys.stderr, level="INFO", format=_LOG_FORMAT)
    if log_to_file:
        logger.add(
            "logs/app.log",
            rotation="500 MB",
            retention="10 days",
            # 失败上下文日志很长，DEBUG 全量落盘在故障期会放大磁盘 IO；
            # 需要完整调试信息时由部署方显式开启 file_level="DEBUG"。
            level=file_level,
            enqueue=True,
            encoding="utf-8",
            format=_LOG_FORMAT,
        )


async def log_requests(request: Request, call_next):
    """绑定 request_id（优先取上游 X-Request-ID），并回写到响应头。"""
    rid = bind_request_id(request.headers.get("X-Request-ID"))
    logger.info("Request: {} {}", request.method, request.url)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        logger.info("Response status: {}", response.status_code)
        return response
    finally:
        # 只清理当前请求的 context；call_next 的子任务已复制带 rid 的上下文
        clear_request_id()
