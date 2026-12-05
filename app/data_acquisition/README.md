# 数据获取层

本项目从「数据获取」角度分两部分，本目录按来源把实现拆到两个互不混放的模块中维护：

| | 第一部分 `vector_retrieval/` | 第二部分 `party_interfaces/` |
| --- | --- | --- |
| 数据来源 | 部署的中间件进程查询 Milvus 数据库 | 甲方提供的查询接口：智策中枢（zc）、能开（nk）、GBase |
| 取回内容 | 与用户问题相似度较高的问答对，含 `metadata` | 用户 / 产品等业务数据（余额、包月费、subsid 等） |
| 调用方式 | `RAG_SERVICE_URL` / `QUERY_KNOWLEDGE_BY_IDS_URL` / `KEYWORDS_URL` / `KNOWLEDGE_IDS_BY_KEYWORD_URL` | `ZC_USER_INFO_API_URL`、能开 OpenAPI、`GBASE_*` 连接池 |
| 参数策略 | 问题清洗 / 摘要 + 区域 + 关键词 | zc 尽可能全量下发参数、由接收方过滤；nk 每个业务专门入参与处理逻辑；GBase 查 subsid |
| 出口 | `retrieved_qa` / `candidate_qa` / `getSimilarQA` 事件 | `matched_qa[].ref_info`、`zc_query_parameter`、`nk_query_parameter` |
| 模块级说明 | [vector_retrieval/README.md](vector_retrieval/README.md) | [party_interfaces/README.md](party_interfaces/README.md) |

两类取数都不含 LLM 生成、附件处理、工作流编排代码；`app/services/` 中保留的是消费这些数据的业务算法，`app/workflow/` 负责编排。

## 目录

```
app/data_acquisition/
├── README.md                       # 本文件：边界、数据流、迁移映射、维护约定
├── vector_retrieval/               # 第一部分：Milvus 中间件 / 向量检索
│   ├── README.md                   # metadata 字段清单与作用
│   ├── client.py                   # RAGService：query / spec_query
│   ├── keywords_client.py          # 关键词表、关键词 -> 知识 ID
│   ├── retrieved_add.py            # 命中关键词后按 ID 补回 QA
│   ├── metadata.py                 # metadata 统一解析（含接口编码解析）
│   └── models.py                   # 检索中间件的数据契约（Pydantic）
└── party_interfaces/               # 第二部分：甲方查询接口
    ├── README.md                   # zc 参数与提取方式、nk 各业务入参、GBase
    ├── info_query.py               # 编排：并发分派 zc / nk / 多接口，回填 ref_info
    ├── parameters.py               # 参数提取与组装：号码、时间、账期、zc/nk 参数字典
    ├── zc.py                       # 智策中枢客户端（全量下发 + Redis 缓存 + 结果重整）
    ├── nk.py                       # 能开接口按业务分派
    ├── gbase.py                    # GBase 连接池
    ├── api_code_extend.py          # api_code 扩展说明查询
    └── nengkai/
        ├── balance.py              # 能开业务：余额
        └── baoyuefei.py            # 能开业务：包月费（含 subsid 查询与结果重整工具）
```

## 一次请求中的两类取数

1. `POST /ask` → `preprocess_query` 产出 `cleaned_question` / `minimal_question` / `extracted_info` / `cached_phone`。
2. **A 侧**：`rag_query` 用清洗后问题与摘要两次检索（top_k 7 / 3，score_threshold 0.3，`region_nums` 含 999）；`candidate_select` 先用关键词 / 知识 ID 补回条目，再按 `metadata` 的「关键匹配」「停止匹配」「过滤规则」过滤并择优。
3. 匹配完成后，`metadata` 中的「查询sql/接口」「多接口」「跳转」决定分支（见 `vector_retrieval/README.md`）。
4. **B 侧**：`info_query` 把 metadata 解析出的接口编码分派给 zc / nk（或多接口服务），并发取数后把结果写入 `matched_qa[].ref_info`，并产出 `zc_query_parameter` / `nk_query_parameter`。
5. `answer_generation` 把 SOP 原文（`answer`）与 `ref_info` 交给 LLM 生成回复；`multi_api` 节点消费 B 侧参数字典调用外部多接口服务。

关键点：**B 侧不直接读 metadata 原文**，只通过 `vector_retrieval.metadata.extract_full_code` 拿到 `接口-XXX` / `能开-XXX` 编码；A 侧不调用任何甲方业务接口。

## 迁移映射（旧路径 → 新模块）

| 旧路径 | 新位置 | 说明 |
| --- | --- | --- |
| `app/services/rag.py` | `vector_retrieval/client.py` | `RAGService` |
| `app/services/retrieved_add.py` | `vector_retrieval/retrieved_add.py` | `RetrievedAddService` |
| `app/services/metadata_utils.py` + `InfoQueryService._extract_full_code` | `vector_retrieval/metadata.py` | metadata 解析统一收敛 |
| `app/infrastructure/keywords.py` | `vector_retrieval/keywords_client.py` | `get_keywords` / `get_ids` |
| `app/domain/models.py` | `vector_retrieval/models.py` | `SearchResultItem` / `SearchResponseData` / `QueryByIdsRequest` |
| `app/services/info_query.py` | `party_interfaces/info_query.py` + `zc.py` + `nk.py` + `parameters.py` | 按职责拆分：编排 / zc / nk / 参数 |
| `app/infrastructure/gbase.py` | `party_interfaces/gbase.py` | `GBasePool` |
| `app/infrastructure/api_code_extend.py` | `party_interfaces/api_code_extend.py` | `get_api_code_extend` |
| `app/infrastructure/nengkai/*.py` | `party_interfaces/nengkai/*.py` | 余额 / 包月费业务 |

旧路径文件保留为**兼容转发层**（只做 re-export，不含实现），`app/core/context.py` 与主要业务服务已直接引用新模块。外部脚本、历史代码若仍用旧 import 路径可继续工作。

## 维护约定

- 新增 / 修改取数实现，只改对应新模块；不要在兼容转发层里写业务逻辑。
- 新增 `metadata` 键：先在 `vector_retrieval/README.md` 登记，解析函数放 `vector_retrieval/metadata.py`。
- 新增 zc 参数：同步 `party_interfaces/parameters.py` 的参数字典与 `party_interfaces/zc.py` 的 `businessInfo`（全量下发，不做按接口白名单裁剪）。
- 新增 nk 业务：在 `party_interfaces/nengkai/` 加实现文件、`party_interfaces/nk.py` 加分派分支、`party_interfaces/README.md` 登记专属入参与处理逻辑。
- 两类模块之间只允许「B 依赖 A 的 metadata 解析结果」，不允许互相直接发起对方上游的 HTTP 调用。

## 验证

```bash
python -m compileall -q app tests
pytest -q
ruff check . --select F
```
