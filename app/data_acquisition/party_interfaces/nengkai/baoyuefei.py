"""能开业务：包月费查询薄适配 + GBase subsid 查询。

HTTP / token / 重试已合流到 client.py 的共享 NengkaiClient；本文件保留
get_subsid_by_tel 与 get_baoyuefei_data 的调用契约，供 NKClient 使用，
不再内嵌任何地址或凭据。

单位换算 / 字段汉化的唯一实现已收敛到同包 display.py，本模块不再重复维护一份。
"""
from loguru import logger

from .client import NengkaiClient


async def get_subsid_by_tel(tel, gbase_pool):
    """根据手机号查询 subsid。

    gbase_pool：由 AppContext 注入的 GBasePool 实例；connect() 幂等，
    启动期建连失败时这里会自动惰性重连，不再依赖启动期必须成功。
    """
    if gbase_pool is None:
        logger.error("未注入 GBase 连接池，无法查询 subsid")
        return None
    try:
        pool = await gbase_pool.connect()
        async with pool.acquire() as conn:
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


# --- 主异步函数（薄适配）---
async def get_baoyuefei_data(tel, subsid, CYCLE, client: NengkaiClient | None = None):
    if client is None:
        logger.error("能开包月费查询缺少 NengkaiClient 注入")
        return {"error": "Failed to get data from baoyuefei 能开 API"}
    try:
        data = await client.query_baoyuefei(str(tel), str(subsid), str(CYCLE))
        result = data.get("result") or {}
        return result.get("BUSIINFOS") or []
    except Exception as exc:  # noqa: BLE001 - 与融合前一致，失败返回 error 字典
        logger.error("能开包月费查询失败: {}", exc)
        return {"error": "Failed to get data from baoyuefei 能开 API"}
