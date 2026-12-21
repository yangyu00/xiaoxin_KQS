"""能开接口（nk）查询路由。

与 zc 不同：每个业务都有专门的访问入参和处理逻辑，因此按 ``api_name`` 逐业务分派，
新增业务时在本文件加分支，并在 ``nengkai/`` 下新增对应实现文件。
"""
from typing import Any

from loguru import logger

from .nengkai.balance import get_balance_data
from .nengkai.baoyuefei import get_baoyuefei_data, get_subsid_by_tel
from .nengkai.client import NengkaiClient


class NKClient:
    def __init__(self, gbase=None, nengkai: NengkaiClient | None = None) -> None:
        self.gbase = gbase
        self.nengkai = nengkai

    async def query(self, api_name: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            logger.info(f"调用能开接口: {api_name}")
            logger.info(f"能开接口可调用参数: {params}")
            data = {}
            if api_name == "baoyuefei":
                tel = params.get("TELNUM")
                cycle = params.get("CYCLE")

                # 通过手机号查询 subsid
                logger.info(f"正在通过手机号 {tel} 查询 subsid...")
                subsid = await get_subsid_by_tel(tel, self.gbase)

                if not subsid:
                    return {
                        "success": False,
                        "data": None,
                        "error": f"未能根据手机号 {tel} 查询到有效的 subsid"
                    }

                logger.info(f"查询到 subsid: {subsid}")

                # 获取包月费数据
                data = await get_baoyuefei_data(tel, subsid, cycle, client=self.nengkai)

            elif api_name == "balance":
                tel = params.get("TELNUM")
                # 获取最新余额数据
                data = await get_balance_data(tel, client=self.nengkai)

            else:
                # 未知 api_name 不能再返回 success=True + 空 data，否则 agent 会
                # 拿空数据继续生成答案，把配置错误伪装成「查询成功」。
                logger.error("不支持的能开接口名称: {}", api_name)
                return {
                    "success": False,
                    "data": None,
                    "error": f"不支持的能开接口名称：{api_name}"
                }

            return {
                "success": True,
                "data": data,
                "error": None
            }

        except Exception as e:
            logger.exception(f"调用接口 {api_name} 失败")
            return {
                "success": False,
                "data": None,
                "error": f"用户信息查询异常: {str(e)}"
            }
