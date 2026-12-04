"""MinIO 异步工具：基于官方 minio 包的对象存储访问。"""
from __future__ import annotations

import asyncio
import os
import traceback
from datetime import timedelta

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


    async def upload_file(self, object_name, file_path):
        """
        上传文件
        object_name: 对象名称（路径）
        file_path: 本地文件路径
        """
        try:
            if not os.path.exists(file_path):
                raise FileNotFoundError(f"File {file_path} not found")

            result = await anyio.to_thread.run_sync(
                self.client.fput_object,
                self.bucket,
                object_name,
                file_path)

            return result
        except:
            exc = traceback.format_exc()
            print(exc, flush=True)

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

    async def api_download(self, filename, bucket=None):
        if bucket:
            self.bucket = bucket
        # 生成下载链接
        url = self.client.presigned_get_object(
            self.bucket,
            filename,
            expires=timedelta(hours=24)
        )
        return url

    async def api_upload(self, filename, bucket=None):
        # 生成上传链接
        if not bucket:
            bucket = self.bucket
        url = self.client.presigned_put_object(
            bucket,
            filename,
            expires=timedelta(hours=1)
        )
        return url

async def main():
    """使用示例"""

    # 方式1: 使用异步上下文管理器
    async with MinioTools() as client:
        try:
            # # 上传文件
            # await client.upload_file(
            #     "/test/test.py",
            #     "./test.py"
            # )
            # # 下载文件
            # await client.download_file("/test/test.py", "./test.pyd")
            # url = client.api_download('/test/test.py')
            # print(url)
            # 上传文件
            url = await client.api_upload("requirements_test.txt")
            local_file = "requirements.txt"
            hd = {'Content-Type': 'text/plain'}
            import requests
            with open(local_file, 'rb') as f:
                res = requests.put(url, data=f, headers=hd)
                print(res.status_code)
                print(res.text)
        except Exception as e:
            print(f"Error: {e}")



if __name__ == "__main__":
    asyncio.run(main())