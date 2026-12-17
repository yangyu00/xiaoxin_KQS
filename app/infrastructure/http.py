"""外部 HTTP 调用的共享客户端工厂与超时策略。

集中管理连接池与超时口径，避免每个服务各自 ``httpx.AsyncClient(...)`` /
``aiohttp.ClientSession()``：

- ``create_async_client`` 供测试或独立进程构造专用客户端；
- ``get_shared_client`` 是应用生命周期内唯一的共享连接池，由 ``AppContext``
  在启动时取得、在 ``aclose()`` 中关闭；
- ``TimeoutPolicy`` 给出按上游类别划分的超时表，各调用点通过
  ``policy.timeout(total=...)`` 取 httpx 超时对象，不再散落魔法数字。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import httpx


@dataclass(frozen=True, slots=True)
class TimeoutPolicy:
    """一类上游的连接 / 读 / 写 / 连接池超时（秒）。"""

    name: str
    connect: float = 5.0
    read: float = 30.0
    write: float = 30.0
    pool: float = 5.0

    def timeout(self, total: float | None = None) -> httpx.Timeout:
        """生成 httpx 超时；``total`` 覆盖 read/write 作为整体上限。"""
        read = total if total is not None else self.read
        write = total if total is not None else self.write
        return httpx.Timeout(
            connect=self.connect, read=read, write=write, pool=self.pool
        )


class TimeoutPolicies:
    """按上游类别划分的超时表；数值与改造前各调用点保持一致口径。"""

    DEFAULT = TimeoutPolicy("default", read=100.0, write=100.0)
    RAG = TimeoutPolicy("rag", read=300.0, write=30.0)
    RAG_BY_IDS = TimeoutPolicy("rag_by_ids", read=60.0, write=30.0)
    INFO_QUERY = TimeoutPolicy("info_query", read=300.0, write=30.0)
    DOC2MD = TimeoutPolicy("doc2md", read=360.0, write=60.0)
    KEYWORDS = TimeoutPolicy("keywords", read=10.0, write=10.0)
    AUX = TimeoutPolicy("aux", read=10.0, write=10.0)


def create_async_client(*, timeout: float = 100.0) -> httpx.AsyncClient:
    """构造一个独立的异步客户端；连接池参数与共享客户端一致。"""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
    )


_shared_client: httpx.AsyncClient | None = None
_shared_lock = threading.Lock()


def get_shared_client() -> httpx.AsyncClient:
    """取得进程内唯一的共享连接池（懒加载，线程安全）。

    各服务通过参数注入取得它，避免模块级 import 时就建立连接；
    ``AppContext.aclose()`` 负责在停机时关闭。
    """
    global _shared_client
    # 测试或停机路径可能直接调用 client.aclose()；此时重建，
    # 避免后续请求拿到已关闭的连接池。
    if _shared_client is None or _shared_client.is_closed:
        with _shared_lock:
            if _shared_client is None or _shared_client.is_closed:
                _shared_client = create_async_client()
    return _shared_client


async def aclose_shared_client() -> None:
    """关闭共享连接池；重复调用安全。"""
    global _shared_client
    client, _shared_client = _shared_client, None
    if client is not None:
        await client.aclose()
