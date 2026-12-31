"""附件文件工具：下载附件并统一调用 doc2md-api 提取 Markdown 正文。

- 每个请求使用独立 ``TemporaryDirectory``，文件名带 request_id + 序号，
  避免并发请求同名附件互相覆盖 / 误删，且崩溃后由 with 清理；
- MinIO 与 doc2md 客户端由 ``AppContext`` 注入（缺省回退到共享连接池），
  在应用生命周期内复用；
- 附件间并发（信号量限流）、整批总超时。
"""
from __future__ import annotations

import asyncio
import os
import tempfile
from typing import Any

import httpx
from loguru import logger

from app.core import deadline as request_deadline
from app.core.defaults import DOC2MD_TIMEOUT as DEFAULT_DOC2MD_TIMEOUT
from app.core.defaults import DOC2MD_URL as DEFAULT_DOC2MD_URL
from app.core.tracing import request_id
from app.infrastructure.http import TimeoutPolicies, get_shared_client
from app.infrastructure.minio_client import MinioTools

# 独立调用 / 测试的占位值来自 app/core/defaults.py；生产值由 AppContext 注入。

# xls / xlsx 不在 doc2md-api 的支持集合内（其内置扩展名不含表格二进制格式），
# 按当前口径跳过，避免 415 中断整批附件。
_SKIP_SUFFIXES = {"xls", "xlsx"}
MAX_CONCURRENT_ATTACHMENTS = 4
# 单文件 doc2md 超时 360s，整批给出略大的上限，防止 N 个附件无限拖住 /ask
BATCH_TIMEOUT_SECONDS = 600.0


class FileTools:
    """附件读取：MinIO 下载 → doc2md-api 转 Markdown → 拼接正文。"""

    @staticmethod
    async def convert_to_markdown(
        file_path: str,
        *,
        client: httpx.AsyncClient | None = None,
        doc2md_url: str = DEFAULT_DOC2MD_URL,
        doc2md_timeout: float = DEFAULT_DOC2MD_TIMEOUT,
    ) -> str | None:
        """调用 doc2md-api 把单个文件转成 Markdown 正文。

        返回 ``None`` 表示上游明确不支持该类型（415）或返回空正文；
        网络错误 / 5xx / 响应解析异常由 ``load_files`` 统一兜底。
        """
        with open(file_path, "rb") as f:
            file_content = f.read()
        filename = os.path.basename(file_path)

        http_client = client or get_shared_client()
        response = await http_client.post(
            doc2md_url,
            files={"file": (filename, file_content)},
            params={"format": "json"},
            timeout=TimeoutPolicies.DOC2MD.timeout(
                total=request_deadline.capped(doc2md_timeout)
            ),
        )
        if response.status_code == 415:
            logger.warning("doc2md-api 不支持该文件类型，已跳过: {}", filename)
            return None
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            return None
        markdown = result.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return None
        return markdown

    @staticmethod
    async def load_files(
        file_id_list: list[str],
        *,
        minio: MinioTools | None = None,
        client: httpx.AsyncClient | None = None,
        doc2md_url: str = DEFAULT_DOC2MD_URL,
        doc2md_timeout: float = DEFAULT_DOC2MD_TIMEOUT,
    ) -> dict[str, Any]:
        """批量读取附件；返回形态保持 ``{"status": bool, "msg": str}``。

        MinIO 客户端与 doc2md 配置均由 AppContext 注入；未注入 MinIO 时明确降级，
        不在工具层自建客户端或读取配置单例。
        """
        if not file_id_list:
            return {"status": False, "msg": "附件内容读取失败"}
        if minio is None:
            return {"status": False, "msg": "附件下载失败"}

        http_client = client or get_shared_client()
        minio_tools = minio
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_ATTACHMENTS)
        results: list[Any] = []

        async def _one(index: int, filename: str) -> str | bool:
            """返回该附件拼入正文的片段；``False`` 表示整批应判为下载失败。"""
            # basename 防路径穿越；request_id + 序号保证跨请求 / 跨附件唯一
            safe_name = os.path.basename(str(filename))
            file_path = os.path.join(
                tmp_dir, f"{request_id()}-{index}-{safe_name}"
            )
            async with semaphore:
                ok = await minio_tools.download_file(
                    object_name=filename, file_path=file_path
                )
                if not ok or not os.path.exists(file_path):
                    return False

                suffix = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
                if suffix in _SKIP_SUFFIXES:
                    return "excel文件暂时无法解析"

                markdown = await FileTools.convert_to_markdown(
                    file_path,
                    client=http_client,
                    doc2md_url=doc2md_url,
                    doc2md_timeout=doc2md_timeout,
                )
                if markdown is None:
                    logger.warning("附件内容提取失败或返回空正文: {}", filename)
                    return ""
                return f"\n 文件内容为：\n{markdown}\n"

        try:
            with tempfile.TemporaryDirectory(prefix="kqs-files-") as tmp_dir:
                gathered = asyncio.gather(
                    *(_one(i, name) for i, name in enumerate(file_id_list)),
                    return_exceptions=True,
                )
                results = await asyncio.wait_for(
                    gathered, timeout=request_deadline.capped(BATCH_TIMEOUT_SECONDS)
                )
        except TimeoutError:
            logger.error("附件批量处理超过 {}s，已取消本批任务", BATCH_TIMEOUT_SECONDS)
            return {"status": False, "msg": "附件处理超时"}
        except Exception:  # noqa: BLE001 - 对外保持原有降级形态
            logger.exception("附件内容提取出错")
            return {"status": False, "msg": "文件工具出错"}

        file_text = ""
        for index, chunk in enumerate(results):
            name = file_id_list[index]
            if isinstance(chunk, BaseException):
                logger.error("附件 {} 处理异常: {}", name, chunk)
                continue
            if chunk is False:
                return {"status": False, "msg": "附件下载失败"}
            file_text += chunk

        if len(file_text) > 2:
            return {"status": True, "msg": file_text}
        return {"status": False, "msg": "附件内容读取失败"}
