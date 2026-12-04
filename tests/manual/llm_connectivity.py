# my_test_unit/test_llm.py
"""
测试 LLM 是否可以通过 DashScope API 正常调用。
使用 .env 中的 LLM_API_KEY、LLM_BASE_URL 和 LLM_MODEL_NAME。
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from openai import AsyncOpenAI
import asyncio

# 获取当前 settings.py 所在目录的父目录（即项目根目录）
BASE_DIR = Path(__file__).resolve().parent.parent
env_path = BASE_DIR / ".env"
load_dotenv(dotenv_path=env_path)
# 加载 .env 文件（假设在项目根目录）
load_dotenv()


async def test_llm():
    client = AsyncOpenAI(
        api_key=os.getenv("LLM_API_KEY"),
        base_url=os.getenv("LLM_BASE_URL"),
    )

    try:
        completion = await client.chat.completions.create(
            model=os.getenv("LLM_MODEL_NAME"),
            messages=[
                {"role": "user", "content": "你好，请介绍一下你自己。"}
            ],
            temperature=0.1,
        )
        answer = completion.choices[0].message.content
        print("✅ LLM 调用成功！")
        print("回答内容：\n", answer)
    except Exception as e:
        print("❌ LLM 调用失败：", str(e))

if __name__ == "__main__":
    asyncio.run(test_llm())
