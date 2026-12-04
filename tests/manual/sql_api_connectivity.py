import os
import argparse
from pathlib import Path

from dotenv import load_dotenv
import httpx
import asyncio

# 获取当前 settings.py 所在目录的父目录（即项目根目录）
BASE_DIR = Path(__file__).resolve().parent.parent
env_path = BASE_DIR / ".env"
load_dotenv(dotenv_path=env_path)
# 加载 .env 文件（假设在项目根目录）
load_dotenv()


async def api_test(api_code: str, phone: str, region_num: str = None):
    # 从 .env 获取 API 地址
    base_url = os.getenv("USER_INFO_API_URL")
    if not base_url:
        print("❌ 错误：未在 .env 中找到 USER_INFO_API_URL")
        return

    staff_no = "00000000"
    payload = {
        "staffNo": staff_no,
        "apiCode": api_code,
        "businessInfo": {
            "servnumber": phone,
            "region": region_num
        }
    }

    print(f"📡 正在调用用户信息接口: {api_code}, 手机号: {phone}，区域编码: {region_num}")
    print(f"📍 请求地址: {base_url}")

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(base_url, json=payload)
            response.raise_for_status()
            result = response.json()

            # 根据 service 逻辑，成功时返回 {"success": True, "data": ..., "error": None}
            data = result.get("result")  # 注意：service 中取的是 result["result"]
            if data is not None:
                print("✅ 用户信息服务调用成功！")
                print("返回数据（截断）：", str(data)[:500] + ("..." if len(str(data)) > 500 else ""))
            else:
                print("⚠️ 接口返回成功，但 data 为空。可能手机号无效或 apiCode 不正确。")
                print("完整响应：", result)

    except httpx.ConnectError:
        print("❌ 连接失败：无法连接到用户信息服务。请检查 URL 或网络。")
    except httpx.TimeoutException:
        print("❌ 请求超时：服务响应过慢或不可达。")
    except httpx.HTTPStatusError as e:
        print(f"❌ HTTP 错误 {e.response.status_code}：{e.response.text}")
    except Exception as e:
        print(f"❌ 发生异常：{str(e)}")


def main():
    parser = argparse.ArgumentParser(description="测试用户信息服务接口")
    parser.add_argument("--api-code", required=True, help="接口编码（apiCode）")
    parser.add_argument("--phone", required=True, help="待查询的手机号")
    parser.add_argument("--region-num", default=None, help="区域编码（可选）")

    args = parser.parse_args()

    asyncio.run(api_test(
        api_code=args.api_code,
        phone=args.phone,
        region_num=args.region_num
    ))


if __name__ == "__main__":
    main()
