"""测试意图 LLM 端点是否可正常调用。

从 `tests/.env` 加载配置，由 `os.getenv` 读取 `INT_LLM_API_KEY` / `INT_LLM_BASE_URL` / `INT_LLM_MODEL_NAME`。
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from openai import AsyncOpenAI
import asyncio

# 定位 tests/ 目录以加载 tests/.env
BASE_DIR = Path(__file__).resolve().parent.parent
env_path = BASE_DIR / ".env"
load_dotenv(dotenv_path=env_path)


async def test_llm():
    client = AsyncOpenAI(
        api_key=os.getenv("INT_LLM_API_KEY"),
        base_url=os.getenv("INT_LLM_BASE_URL"),
    )

    try:
        completion = await client.chat.completions.create(
            model=os.getenv("INT_LLM_MODEL_NAME"),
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
