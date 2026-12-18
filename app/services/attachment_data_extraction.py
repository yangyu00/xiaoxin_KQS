"""附件数据抽取服务：按 file_id_list 读取附件内容。"""
from __future__ import annotations

from typing import Any, Dict, List

import httpx

from app.infrastructure.file_tools import (
    DEFAULT_DOC2MD_TIMEOUT,
    DEFAULT_DOC2MD_URL,
    FileTools,
)
from app.infrastructure.minio_client import MinioTools


class AttachmentDataExtractService:
    """具体提取（MinIO 下载 + doc2md-api 转 Markdown）由 ``FileTools`` 实现，
    本服务只做编排；依赖由 ``AppContext`` 注入，不再在内部临时创建客户端。"""

    def __init__(
        self,
        minio: MinioTools | None = None,
        http: httpx.AsyncClient | None = None,
        *,
        doc2md_url: str = DEFAULT_DOC2MD_URL,
        doc2md_timeout: float = DEFAULT_DOC2MD_TIMEOUT,
    ) -> None:
        # 配置值由 AppContext 注入，模块内不读取全局 settings 单例
        self._minio = minio
        self._http = http
        self._doc2md_url = doc2md_url
        self._doc2md_timeout = doc2md_timeout

    async def attachment_data_extract(self, file_id_list: List[str]) -> Dict[str, Any]:
        return await FileTools.load_files(
            file_id_list,
            minio=self._minio,
            client=self._http,
            doc2md_url=self._doc2md_url,
            doc2md_timeout=self._doc2md_timeout,
        )
