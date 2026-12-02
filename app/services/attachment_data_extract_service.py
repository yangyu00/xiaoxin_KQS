from typing import Optional, List, Dict, Any

from app.utils.file_tools import FileTools


class AttachmentDataExtractService:
    """专门处理用户问题预处理的服务。"""

    async def attachment_data_extract(self, file_id_list: List[str]) -> Dict[str, Any]:
        result = await FileTools.load_files(file_id_list)
        return result
