"""外部上游地址与超时的**唯一默认值来源**。

此前各取数模块各自声明 ``DEFAULT_*`` 占位值，``Settings`` 里又写了一份同样的
字面量，改一处容易漏另一处。现在两边都引用本模块：

- ``Settings`` 的 ``_str`` / ``_int`` / ``_float`` 默认值；
- 各取数 / 基础设施模块独立调用时的 ``DEFAULT_*`` 别名。

生产地址仍由 ``AppContext`` 从 ``Settings`` 显式注入，这里的常量只用于
「未注入时」的独立调用与测试，语义与取值均与改造前一致。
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
