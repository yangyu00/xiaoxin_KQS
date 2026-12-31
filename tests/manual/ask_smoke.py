import asyncio
import json

import httpx

BASE_URL = "http://localhost:23333"
ASK_ENDPOINT = f"{BASE_URL}/ask"

TEST_CASES = [
    # {
    #     "question": "15020868271 跨省宽带拆机故障 "
    # },
    {
        "question": "15020868270 宽带移机故障"
    }
]


async def stream_ask_api_test():
    async with httpx.AsyncClient(timeout=300.0) as client:
        for i, case in enumerate(TEST_CASES, 1):
            print(f"\n--- 测试用例 {i} ---")
            print(f"请求: {case}")

            try:
                async with client.stream("POST", ASK_ENDPOINT, json=case) as response:
                    if response.status_code != 200:
                        print(f"HTTP 错误: {response.status_code}")
                        continue

                    async for line in response.aiter_lines():
                        line = line.strip()
                        if line.startswith("data: "):
                            data = line[6:]  # 移除 "data: "
                            if data == "[DONE]":
                                print("✅ 流结束")
                                break
                            try:
                                payload = json.loads(data)
                                print(f"⬅️ 节点输出: {payload}")
                            except Exception as e:
                                print(f"解析错误: {e}, 原始数据: {data}")
            except Exception as e:
                print(f"请求异常: {str(e)}")


if __name__ == "__main__":
    asyncio.run(stream_ask_api_test())
