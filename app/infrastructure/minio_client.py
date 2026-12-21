"""MinIO 工具：基于官方同步 SDK 的对象存储访问，由 AppContext 显式注入。

SDK 本身是同步的，下载动作通过 ``anyio.to_thread`` 放到线程池，避免阻塞
事件循环；客户端在应用生命周期内复用一份，不再每个附件 new 一次。
"""
from __future__ import annotations

import anyio
from loguru import logger
from minio import Minio

from app.core.defaults import MINIO_BUCKET as DEFAULT_BUCKET
from app.core.settings import MinIOSettings

# 默认桶名来自 app/core/defaults.py（无对应环境变量）。


class MinioTools:
    def __init__(self, config: MinIOSettings, *, bucket: str = DEFAULT_BUCKET):
        # 配置由 AppContext 注入
        cfg = config
        self.bucket = bucket
        self.client = Minio(
            endpoint=f"{cfg.host}:{cfg.port}",
            access_key=cfg.access_key,
            secret_key=cfg.secret_key,
            secure=cfg.secure,
        )

    async def download_file(self, object_name: str, file_path: str) -> bool:
        """下载对象到本地路径；失败写日志并返回 False，不吞成静默 None。"""
        try:
            await anyio.to_thread.run_sync(
                self.client.fget_object,
                self.bucket,
                object_name,
                file_path,
            )
            return True
        except Exception as exc:  # noqa: BLE001 - 对外只暴露布尔结果
            logger.error("MinIO 下载失败 bucket={} object={}: {}", self.bucket, object_name, exc)
            return False
