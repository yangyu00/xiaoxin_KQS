"""外部上游地址与超时的**唯一默认值来源**。

- ``Settings`` 的 ``_str`` / ``_int`` / ``_float`` 默认值；
- 各取数 / 基础设施模块独立调用时的 ``DEFAULT_*`` 别名。

生产地址仍由 ``AppContext`` 从 ``Settings`` 显式注入，这里的常量只用于
「未注入时」的独立调用与测试。
"""
from __future__ import annotations

# 本机 RAG / 知识检索服务
RAG_SERVICE_URL = "http://localhost:8001"
QUERY_KNOWLEDGE_BY_IDS_URL = "http://localhost:8001"

# 智策中枢接口
ZC_USER_INFO_API_URL = "http://localhost:8002"
INFO_QUERY_TIMEOUT = 300
ZHICE_STAFF_NO = "00000000"

# 本机 8005 端口的一组服务
API_CODE_EXTEND_URL = "http://localhost:8005"
HISTORY_LOG_URL = "http://localhost:8005"
KEYWORDS_URL = "http://localhost:8005"
KNOWLEDGE_IDS_BY_KEYWORD_URL = "http://localhost:8005"

# 文档转换
DOC2MD_URL = "http://localhost:23345/api/v1/convert"
DOC2MD_TIMEOUT = 360.0

# 对象存储（无对应环境变量，仅模块内默认桶名）
MINIO_BUCKET = "xagent"

# 请求级运行约束：代码内固定，不占 .env 的 72 键集合，换环境无需改配置。
# 单次 /ask 的端到端上限（秒）：到点正常发 [DONE] 收尾，不抛异常、不改事件形状。
ASK_TIMEOUT_SECONDS = 600.0
# 同时在途的请求数上限（等待式信号量，超限排队而非拒绝）。
MAX_CONCURRENT_REQUESTS = 32
# LangGraph 单轮步数上限（14 节点 + 少量重复执行留余量），避免异常路由绕圈。
WORKFLOW_RECURSION_LIMIT = 40
# Executor Agent 子图的递归上限：显式注入，不再依赖框架默认值；
# 与外层同值同源，但独立常量便于按子图工具循环轮数单独调整。
AGENT_RECURSION_LIMIT = 40
# /getSimilarQA 非流式接口的端到端上限（秒）：到点返回已收集结果，不抛异常。
GET_SIMILAR_QA_TIMEOUT_SECONDS = 120.0
# 启动期 LLM 预热降级快照的有效期；到期后由 /ready 做一次轻量重探决定是否自愈。
STARTUP_DEGRADED_TTL_SECONDS = 300.0
# 重探的单次上限，避免慢上游拖住编排系统的健康检查。
STARTUP_REPROBE_TIMEOUT_SECONDS = 5.0
