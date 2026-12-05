"""能开业务：包月费查询（BLARQryBillCallInfo）+ GBase subsid 查询 + 结果重整工具。

原位于 ``app/infrastructure/nengkai/baoyuefei.py``，实现已迁至本模块；旧路径保留兼容转发。"""
from loguru import logger
import aiohttp


async def get_subsid_by_tel(tel, gbase_pool):
    """根据手机号查询 subsid。

    gbase_pool：由 AppContext 注入的 GBasePool 实例，复用其已建立的 aiomysql 连接池。
    """
    if gbase_pool is None:
        logger.error("未注入 GBase 连接池，无法查询 subsid")
        return None
    try:
        async with gbase_pool.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                # 执行SQL查询
                sql = """SELECT subsid FROM subscriber WHERE servnumber=%s AND active='1'"""
                await cursor.execute(sql, (tel,))
                result = await cursor.fetchone()

                # 如果查询到结果，返回 subsid
                if result:
                    return result.get('subsid')
                else:
                    return None
    except Exception as e:
        logger.error(f"查询 subsid 失败: {e}", exc_info=True)
        return None


# --- 键值映射逻辑 ---
def convert_units(data):
    """
    转换包月量数据中的单位和数值。
    1. 如果 attrType 为 '2' (秒)，则转换为 '101' (分钟)，并将相关量除以 60。
    2. 如果 attrType 为 '5' (MB)，则转换为 '102' (GB)，并将相关量除以 1024。
    """
    if isinstance(data, list):
        for package in data:
            # 每个套餐可能包含多个资费项，都在 privList 中
            priv_list = package.get('privList', [])
            if isinstance(priv_list, list):
                for priv in priv_list:
                    attr_type = priv.get('attrType')

                    # 处理时长：秒 -> 分钟
                    if attr_type == '2':
                        priv['attrType'] = '101'
                        # 转换主套餐的量
                        for key in ['freeVolumn', 'usageVolumn', 'leftVolumn', 'overVolumn']:
                            if key in priv and priv[key]:
                                try:
                                    priv[key] = str(round(float(priv[key]) / 60, 2))
                                except ValueError:
                                    # 如果转换失败，保持原值
                                    pass

                        # 转换共享成员的用量 (usedRes)
                        share_info_list = priv.get('shareinfoList', [])
                        if isinstance(share_info_list, list):
                            for member in share_info_list:
                                if 'usedRes' in member and member['usedRes']:
                                    try:
                                        member['usedRes'] = str(round(float(member['usedRes']) / 60, 2))
                                    except ValueError:
                                        pass

                    # 处理流量：MB -> GB
                    elif attr_type == '5':
                        priv['attrType'] = '102'
                        # 转换主套餐的量
                        for key in ['freeVolumn', 'usageVolumn', 'leftVolumn', 'overVolumn']:
                            if key in priv and priv[key]:
                                try:
                                    priv[key] = str(round(float(priv[key]) / 1024, 2))
                                except ValueError:
                                    pass

                        # 转换共享成员的用量 (usedRes)
                        share_info_list = priv.get('shareinfoList', [])
                        if isinstance(share_info_list, list):
                            for member in share_info_list:
                                if 'usedRes' in member and member['usedRes']:
                                    try:
                                        member['usedRes'] = str(round(float(member['usedRes']) / 1024, 2))
                                    except ValueError:
                                        pass
    return data


def rename_keys(data):
    mapping = {
        "packageOID": "套餐ID", "packageName": "套餐名称", "packageDesc": "套餐描述",
        "prodType": "类型(产品包、产品、优惠)", "privList": "资费列表", "tariffPlanID": "资费政策ID",
        "freeType": "通讯类型", "attrType": "量的单位", "freeVolumn": "赠送的总量",
        "usageVolumn": "已经使用的量", "leftVolumn": "剩余量", "freeName": "资费政策名称",
        "subsType": "用户类型", "freeBeginTime": "此项目开始时间", "freeEndTime": "此项目失效时间",
        "overVolumn": "超出使用量", "includeOnceTarif": "是否包含叠加套餐", "unit": "量的单位", "usedRes": "已经使用的量"
    }
    mapping2 = {"1": "次数", "2": "时长(秒)", "3": "费用(分)", "4": "流量(KB)", "5": "流量(MB)", "6": "时长(小时)",
                "101": "时长(分钟)", "102": "流量(GB)"}
    mapping3 = {"0": "默认", "1": "自有套餐", "2": "普通GPRS", "3": "随E行数据卡", "4": "G3上网本",
                "5": "不限量GPRS套餐用户", }

    if isinstance(data, dict):
        new_data = {}
        for key, value in data.items():
            new_key = mapping.get(key, key)
            if new_key == "量的单位":
                value = mapping2.get(str(value), value)
            elif new_key == "用户类型":
                value = mapping3.get(str(value), value)
            elif new_key == "是否包含叠加套餐":
                value = "包含" if str(value) == "1" else "不包含"
            new_data[new_key] = rename_keys(value)
        return new_data
    elif isinstance(data, list):
        return [rename_keys(item) for item in data]
    else:
        return data


# --- 异步获取 Token ---
async def get_nengkai_token():
    url = "http://134.80.173.214:80/openapi/restOauth2Server/access_token"
    payload = "grant_type=client_credentials&client_id=202603171817571291000047&client_secret=aadf7ccc4ad2aff2d9f1dc7b102cabb5"
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=payload) as response:
            response_data = await response.json(content_type=None)
            return response_data.get("access_token")


# --- 异步获取包月费数据 ---
async def get_nengkai_baoyuefei_data(tel, subsid, CYCLE, access_token):
    url = f"http://134.80.173.214:80/openapi/AccountService?method=BLARQryBillCallInfo&access_token={access_token}"
    payload = {"TELNUM": str(tel), "SUBSID": str(subsid), "CYCLE": str(CYCLE)}
    headers = {'charset': 'UTF-8', 'Content-Type': 'application/json'}

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as response:
            response_data = await response.json(content_type=None)
            if response_data.get('res_desc') == "SUCCESS":
                return response_data
            else:
                return None


# --- 主异步函数 ---
async def get_baoyuefei_data(tel, subsid, CYCLE):
    access_token = await get_nengkai_token()
    if not access_token:
        return {"error": "Failed to get baoyuefei access token"}

    nengkai_data = await get_nengkai_baoyuefei_data(tel, subsid, CYCLE, access_token)
    if not nengkai_data:
        return {"error": "Failed to get data from baoyuefei 能开 API"}

    return nengkai_data['result']['BUSIINFOS']
