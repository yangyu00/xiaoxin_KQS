from typing import List, Dict, Any

from app.infrastructure.file_tools import FileTools


class AttachmentDataExtractService:
    """附件数据抽取服务：按 file_id_list 读取附件内容。"""

    async def attachment_data_extract(self, file_id_list: List[str]) -> Dict[str, Any]:
        result = await FileTools.load_files(file_id_list)
        return result
