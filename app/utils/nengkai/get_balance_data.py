import asyncio
from loguru import logger
import aiohttp


# --- 异步获取 Token ---
async def get_nengkai_token():
    url = "http://134.80.220.55:80/openapi/restOauth2Server/access_token"
    payload = "grant_type=client_credentials&client_id=202501071552237271000487&client_secret=966e2e4948ab608a67568563933e3a3e"
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=payload) as response:
            response_data = await response.json(content_type=None)
            return response_data.get("access_token")


# --- 异步获取包月费数据 ---
async def get_nengkai_balance_data(tel, access_token):
    url = f"http://134.80.220.55:80/openapi/httpService/UserService?access_token={access_token}&method=qryAccBalance&format=json"
    payload = {
        "TELNUM": str(tel),
        "VERSION": "1.0.0"
    }
    headers = {'Content-Type': 'application/json; charset=gbk', 'Accept-Encoding': 'gzip, deflate'}

    async with aiohttp.ClientSession() as session:
        for i in range(1, 15):
            try:
                async with session.post(url, headers=headers, json=payload, timeout=5) as response:
                    response_data = await response.json(content_type=None)
                    if response_data['res_code'] == '0' and response_data['res_desc'] == 'Success':
                        return response_data['result']
                    if response_data['res_code'] == '966085' and '销户' in response_data['res_desc']:
                        return response_data
            except Exception as e:
                continue
        else:
            return False


# --- 主异步函数 ---
async def get_balance_data(tel):
    access_token = await get_nengkai_token()
    if not access_token:
        return {"error": "Failed to get balance access token"}

    nengkai_data = await get_nengkai_balance_data(tel, access_token)
    if not nengkai_data:
        return {"error": "Failed to get data from balance 能开 API"}

    return nengkai_data


async def main(tel):
    data = await get_balance_data(tel)
    print(data)


if __name__ == '__main__':
    asyncio.run(main("19819791207"))
