"""附件文件工具：下载附件并统一调用 doc2md-api 提取 Markdown 正文。

替换说明：
- 原实现按后缀把图片发往图片解析接口（JSON + base64 data URI），
  把 doc/docx/pdf 发往文件解析接口（multipart ``file``），并把上游整个
  JSON 响应 ``str()`` 拼进提示词文本。
- 现统一走 doc2md-api 的 ``POST /api/v1/convert``（multipart ``file``，
  ``format=json``），只取响应里的 ``markdown`` 字段作为附件正文；
  上游的请求 ID / 解析器 / 产物 URL 等元数据不再进入业务提示词。
"""
from __future__ import annotations

import os
import traceback
from pathlib import Path

import aiohttp
from loguru import logger

from app.core.settings import settings, BASE_DIR
from app.infrastructure.minio_client import MinioTools

# xls / xlsx 不在 doc2md-api 的支持集合内（其内置扩展名不含表格二进制格式），
# 保留原有「暂不解析」行为，避免 415 中断整批附件。
_SKIP_SUFFIXES = {"xls", "xlsx"}


class FileTools:
    """附件读取：MinIO 下载 → doc2md-api 转 Markdown → 拼接正文。"""

    @staticmethod
    async def convert_to_markdown(file_path: str) -> str | None:
        """调用 doc2md-api 把单个文件转成 Markdown 正文。

        返回 ``None`` 表示上游明确不支持该类型（415）或返回空正文；
        网络错误 / 5xx / 响应解析异常由 ``load_files`` 统一兜底。
        """
        with open(file_path, "rb") as f:
            file_content = f.read()

        data = aiohttp.FormData()
        data.add_field("file", file_content, filename=os.path.basename(file_path))
        timeout = aiohttp.ClientTimeout(total=settings.DOC2MD_TIMEOUT)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                url=settings.DOC2MD_URL,
                data=data,
                params={"format": "json"},
            ) as resp:
                if resp.status == 415:
                    logger.warning(
                        "doc2md-api 不支持该文件类型，已跳过: {}", os.path.basename(file_path)
                    )
                    return None
                resp.raise_for_status()
                result = await resp.json()

        if not isinstance(result, dict):
            return None
        markdown = result.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return None
        return markdown

    @staticmethod
    async def load_files(file_id_list):
        file_text = ""
        dir_path: Path = BASE_DIR / "files"
        dir_path.mkdir(parents=True, exist_ok=True)
        try:
            for filename in file_id_list:
                file_path = str(dir_path / filename)
                async with MinioTools() as client:
                    await client.download_file(object_name=filename, file_path=file_path)
                if not os.path.exists(file_path):
                    return {"status": False, "msg": "附件下载失败"}

                file_suffix = filename.split('.')[-1].lower()
                if file_suffix in _SKIP_SUFFIXES:
                    file_text += 'excel文件暂时无法解析'
                    continue

                markdown = await FileTools.convert_to_markdown(file_path)
                if markdown is None:
                    logger.warning("附件内容提取失败或返回空正文: {}", filename)
                    continue
                file_text += f"\n 文件内容为：\n{markdown}\n"

            if len(file_text) > 2:
                return {"status": True, "msg": file_text}
            return {"status": False, "msg": "附件内容读取失败"}
        except Exception:
            exc = traceback.format_exc()
            logger.error("附件内容提取出错: {}", exc)
            return {"status": False, "msg": "文件工具出错"}
        finally:
            # 删除本地暂存的附件
            for filename in file_id_list:
                try:
                    os.remove(dir_path / filename)
                except OSError:
                    pass
