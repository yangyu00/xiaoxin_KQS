import httpx
import json

BASE_URL = "http://localhost:23333"
SEARCH_ENDPOINT = f"{BASE_URL}/getSimilarQA"

TEST_CASES = [
    {
        "query": "15020868270 宽带移机故障",
        "region_num": None  # 根据接口定义，region_num 是可选的
    }
]


async def get_similar_qa_test():
    async with httpx.AsyncClient(timeout=30.0) as client:
        for i, case in enumerate(TEST_CASES, 1):
            print(f"\n--- 测试用例 {i} ---")
            print(f"请求参数: {case}")
            try:
                # 1. 发送 POST 请求 (非流式) 
                response = await client.post(SEARCH_ENDPOINT, json=case)

                if response.status_code != 200:
                    print(f"❌ HTTP 错误: {response.status_code}")
                    print(response.text)
                    continue

                # 2. 解析 JSON 响应
                data = response.json()
                print(f"✅ 响应状态码: {response.status_code}")
                print(f"⬅️ 查询语句: {data.get('query')}")
                print(f"⬅️ 耗时: {data.get('search_time_ms')}ms")
                print(f"⬅️ 结果数量: {data.get('total')}")

                # 3. 打印具体的搜索结果
                results = data.get('results', [])
                for idx, item in enumerate(results):
                    print(f"   [{idx + 1}] 问题: {item.get('question')}")
                    # 如果结果中包含答案或其他字段，也可以打印出来
                    print(f"       答案: {item.get('answer')[:50]}...")

            except Exception as e:
                print(f"❌ 请求异常: {str(e)}")


if __name__ == "__main__":
    import asyncio

    asyncio.run(get_similar_qa_test())