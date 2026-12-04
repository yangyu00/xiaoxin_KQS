"""日志配置：与业务代码解耦，入口层只需调用一次 ``configure_logging``。"""
from __future__ import annotations

import sys

from fastapi import Request
from loguru import logger

_LOG_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{name}:{line}</cyan> - <level>{message}</level>"
)


def configure_logging(*, log_to_file: bool = True) -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO", format=_LOG_FORMAT)
    if log_to_file:
        logger.add(
            "logs/app.log",
            rotation="500 MB",
            retention="10 days",
            level="DEBUG",
            enqueue=True,
            encoding="utf-8",
        )


async def log_requests(request: Request, call_next):
    logger.info("Request: {} {}", request.method, request.url)
    response = await call_next(request)
    logger.info("Response status: {}", response.status_code)
    return response
