"""全应用唯一的「当前时间」入口。

业务口径依赖容器本地时区（Dockerfile 固定 TZ=Asia/Shanghai），本模块**不做**
时区转换。时间基准只有一处；``domain/zhice_params.py`` 等纯函数仍可用参数
``now`` 显式注入。

注意这是无时区信息的 naive datetime，与上游接口的 ``YYYY-MM-DD HH:mm:ss``
字符串口径一致；不要把这里直接换成 aware datetime，会波及参数解析与展示。
"""
from __future__ import annotations

from datetime import datetime


def now() -> datetime:
    return datetime.now()
