# -*-coding: utf-8 -*-
"""
@Author  : LiMingYang
@Time    :2026/1/29 15:22
@File    :file_tools.py
@Description: 处理文件的工具类
"""
import base64
import json
import os
import traceback

import aiohttp
from app.core.config import config, BASE_DIR
from app.utils.minio_tools import MinioTools


class FileTools:

    @staticmethod
    def find(dir_path, file_id):
        for root, dirs, files in os.walk(dir_path):
            for f in files:
                print(f, file_id)
                if file_id in f:
                    return f
        return False

    @staticmethod
    def encode_image(image_path):
        with open(image_path, "rb") as image_file:
            base64_image = base64.b64encode(image_file.read()).decode("utf-8")
        return base64_image

    @staticmethod
    async def load_img(img_path):
        img_type = img_path.split('.')[-1]
        base64_image = FileTools.encode_image(img_path)
        post_data = {"img_data": f"data:image/{img_type};base64,{base64_image}"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=360)) as session:
            async with session.post(url=config.VLM2MD_URL, json=post_data) as resp:
                resp.raise_for_status()
                result = await resp.json()
                return result

    @staticmethod
    async def load_doc_pdf(file_path):
        with open(file_path, "rb") as f:
            file_content = f.read()
        data = aiohttp.FormData()
        data.add_field(
            "file",
            file_content,
            filename=file_path.split('/')[-1]
        )
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=360)) as session:
            async with session.post(url=config.FILE2MD_URL, data=data) as resp:
                resp.raise_for_status()
                result = await resp.json()
                return result

    @staticmethod
    async def load_files(file_id_list):
        file_text = ""
        dir_path = BASE_DIR / "files"
        try:
            for filename in file_id_list:
                file_path = str(dir_path / filename)
                async with MinioTools() as client:
                    resp = await client.download_file(object_name=filename, file_path=file_path)
                file_suffix = filename.split('.')[-1].lower()
                if not os.path.exists(file_path):
                    return {"status": False, "msg": "附件下载失败"}
                if file_suffix in ['xlsx', 'xls']:
                    file_text += 'excel文件暂时无法解析'
                    continue
                if file_suffix in ['png', 'jpg', 'jpeg']:
                    result = await FileTools.load_img(file_path)
                    if not result:
                        return {"status": False, "msg": "附件内容读取失败"}
                    file_text += str(result)
                if file_suffix in ['doc', 'docx', 'pdf']:
                    result = await FileTools.load_doc_pdf(file_path)
                    file_text += f"\n 文件内容为：{str(result)}"
            if len(file_text) > 2:
                return {"status": True, "msg": file_text}
            else:
                return {"status": False, "msg": "附件内容读取失败"}
        except:
            exc = traceback.format_exc()
            print('err:', exc, flush=True)
            return {"status": False, "msg": "文件工具出错"}
        finally:
            # 删除本地存储的附件
            for filename in file_id_list:
                try:
                    file_path = dir_path + filename
                    os.remove(file_path)
                except:
                    pass


if __name__ == "__main__":
    ...
    import asyncio

    # phone = "13963752315"
    # asyncio.run(FileTools.load_img('../../tests/test.png'))
    # asyncio.run(FileTools.load_file(['../../tests/test.pdf']))
    # res = asyncio.run(FileTools.load_files(['d3156e70604246959baf29babf5bc95f']))

    # print(res)
