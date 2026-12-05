"""数据获取层：按「数据来源」把两类取数实现分开维护。

- ``vector_retrieval``：部署的中间件进程 / Milvus 向量检索，返回带 ``metadata`` 的相似 QA。
- ``party_interfaces``：甲方提供的查询接口（智策中枢 zc、能开 nk、GBase），返回用户 / 产品等业务数据。

两类实现互不混放；原 ``app/services/*`` 与 ``app/infrastructure/*`` 中的旧路径仅保留兼容转发。
详见本目录 README.md 及各子模块 README.md。
"""
