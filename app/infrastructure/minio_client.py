"""MinIO 异步工具：基于官方 minio 包的对象存储访问。"""
from __future__ import annotations

import traceback

import anyio
from minio import Minio

from app.core.settings import settings


class MinioTools:
    """异步 MinIO 客户端工具类 - 基于官方 minio 包"""

    def __init__(self):
        self.endpoint = f"{settings.MINIO.host}:{settings.MINIO.port}"
        self.access_key = settings.MINIO.access_key
        self.secret_key = settings.MINIO.secret_key
        self.secure = settings.MINIO.secure
        self.bucket = "xagent"
        self.client = None

    def __enter__(self):
        """同步上下文管理器入口"""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """同步上下文管理器退出"""
        self.close()

    async def __aenter__(self):
        """异步上下文管理器入口"""
        await self.connect_async()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器退出"""
        await self.close_async()

    def connect(self):
        """同步建立连接"""
        self.client = Minio(
            endpoint=self.endpoint,
            access_key=self.access_key,
            secret_key=self.secret_key,
            secure=self.secure
        )


    async def connect_async(self):
        """异步建立连接（在异步环境中运行）"""
        # Minio 客户端本身是同步的，但在异步环境中可以运行在线程池
        await anyio.to_thread.run_sync(self.connect)

    def close(self):
        """同步关闭连接"""
        if self.client:
            self.client = None

    async def close_async(self):
        """异步关闭连接"""
        await anyio.to_thread.run_sync(self.close)


    async def download_file(self, object_name, file_path):
        """
        下载文件
        object_name: 对象名称
        file_path: 本地保存路径
        Returns:
        bool: 是否下载成功
        """
        try:
            await anyio.to_thread.run_sync(
                self.client.fget_object,
                self.bucket,
                object_name,
                file_path,
            )

            return True
        except:
            exc = traceback.format_exc()
            print(exc, flush=True)
