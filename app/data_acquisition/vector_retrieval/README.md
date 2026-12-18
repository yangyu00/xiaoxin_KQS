# 第一部分：向量检索（Milvus 中间件）

## 职责与边界

- 数据来源：部署方提供的**中间件进程**（内部查 Milvus）。本仓库不直连 Milvus，全部通过 HTTP 取数：
  - `RAG_SERVICE_URL`：相似问答检索（`POST`，入参 `query` / `top_k` / `score_threshold` / `region_nums`）
  - `QUERY_KNOWLEDGE_BY_IDS_URL`：按 ID 批量取回知识条目（`QueryByIdsRequest`）
  - `KEYWORDS_URL` / `KNOWLEDGE_IDS_BY_KEYWORD_URL`：关键词表与「关键词 → 知识 ID」
  - 端点全部在 `app/core/settings.py` 中定义，业务代码不内嵌地址。
- 输出：统一的 QA 字典 `{index, access_key, question, answer, metadata}`，即 `GraphState.retrieved_qa`。
- 不含甲方业务接口取数（zc / nk / GBase），那部分见 [`../party_interfaces/README.md`](../party_interfaces/README.md)。
- 对外的 `getSimilarQA` 事件（`app/services/get_similar_qa.py`）只是把候选组装成 `SearchResultItem`，**不回传 metadata**（`metadata={}`）。

## 文件清单

| 文件 | 职责 |
| --- | --- |
| `client.py` | `RAGService.query`（清洗后问题 + 摘要两次检索）、`RAGService.spec_query`（按 ID 取回） |
| `keywords_client.py` | `get_keywords()`、`get_ids(keyword)`；均可传可选 `reasons` 收集 HTTP 非 200 / 异常 / 空结果 / 非列表结构的原因 |
| `retrieved_add.py` | `RetrievedAddService.add_retrieved_with_reasons`：命中关键词后按 ID 补回 QA 条目，并返回召回链路原因；`add_retrieved` 为薄封装 |
| `metadata.py` | metadata 统一解析：跳转 / 多接口 / 是否需要查业务数据 / 接口编码 |
| `models.py` | `SearchResultItem`、`SearchResponseData`、`QueryByIdsRequest`（Pydantic v2） |

## 取数与归一化链路

1. `rag_query` 节点调用 `RAGService.query(cleaned_question, minimal_question, region_num, include_999)`：
   两次检索分别 `top_k=7` 与 `top_k=3`、`score_threshold=0.3`；`include_999=True` 时 `region_nums = [region, "999"]`（region 为空或 999 时只查 999），`include_999=False` 时 `region_nums = [region]`（region 为空则为空列表）。按 `id` 去重、保留 `similarity_score` 最高者，降序后编号 `index` 从 1 开始。
2. 每次检索结果转成 QA 字典时复制 `metadata` 并**丢弃 `metadata["content"]`**（答案取顶层 `content` 字段）。
3. `candidate_select` 节点先调 `RetrievedAddService.add_retrieved_with_reasons`：取关键词表 → 保留出现在原始问题中的关键词 → 按关键词取知识 ID → `QueryByIdsRequest(ids=...)` 查回条目；请求体字段见 `models.py`：`ids`（`list[str]`，必填）、`collection_name`（`str | None`，默认 `None`）、`region_num`（`str | None`，默认 `None`）；新增条目 `index = len(retrieved_qa)+1`，同样把 `metadata["content"]` 作为 `answer` 后 pop。每条成功补回都会留一条 `补回候选 access_key=..., index=..., q: ...`（与 `因access_key重复排除补回候选q: ...` 对称），末尾另有 `补回 N 条候选` 汇总。`原因列表` 连同规则过滤、LLM 择优的排除原因，由 `candidate_select` 节点逐条写成 `logs` 事件（`type` / `current_node` / `node_state` / `output` / `request_id`），不入 GraphState。
4. `spec_query` 用于 `is_spec_answer`（固定知识 ID `202607071721250166` 取回规则文本）与按 ID 补充场景，转换规则同上。
5. 候选过滤 / 择优：`rule_match`（关键匹配、停止匹配）、`candidate_selection`（过滤规则、最多 5 个）、`qa_matching`（LLM 唯一匹配 / 择优）。

## metadata 字段清单（按代码分析）

### 一、驱动流程的字段（代码直接按名读取）

| 字段 | 值形态 / 样例 | 读取位置 | 作用 |
| --- | --- | --- | --- |
| `content` | 字符串，答案正文 | `client.py`（query / spec_query）、`retrieved_add.py` | 作为 QA 的 `answer`，随后从 metadata 中 pop 去除冗余；`query` 路径下答案取顶层 `content`，故 metadata 中的 `content` 被丢弃 |
| `查询sql/接口` | `接口-XXZNT_ZLWT_SWWT`、`接口-YESY_JFBKJCX`、`接口-XXZNT_ZLWT_JZBKCX`、`能开-baoyuefei` 等 | `metadata.needs_info_query`（`qa_matching.py` / `stuff_matched_qa.py`）、`metadata.extract_full_code`（B 侧 `info_query`） | 非空即置 `needs_info_query=True` → 进入 `info_query` 节点；前缀 `接口-` 走智策中枢 zc，`能开-` 走能开 nk；解析出的 `api_code` 回填到 `matched_qa`，供 `answer_generation` 打日志、查 `api_code_extend`、决定是否发 `formTable` |
| `多接口` | 任意非 `None` 值（代码只判断键是否存在） | `metadata.extract_multi_api` / `extract_full_code` | 置 `is_multi_api=True`；分组结果记为 `接口-多接口`，本侧只回填占位字符串 `"多接口类型"`，`after_info_query` 后转 `multi_api` 节点，由节点内 Executor Agent 用 zc/nk 参数字典实际取数 |
| `跳转` | 如 `"流量"`（样例 `access_key=202606051838550257`） | `metadata.extract_redirection` | 置 `needs_redirection=True` 且 `redirection_uri` = 该值 → `redirection` 节点发 `redirection` 事件（`access_key` / `cached_phone` / `session_id` / `redirection_uri`） |
| `关键匹配` | 规则字符串：`/*正则*/`、`(...)` AND 组、逗号 / 顿号分隔的 OR 项 | `app/services/rule_match.py` | 非空时用户问题必须命中任一规则才保留该 QA；文本会去标点、转大写后比对 |
| `停止匹配` | 同上 | `app/services/rule_match.py` | 命中即直接丢弃该 QA（优先于关键匹配） |
| `过滤规则` | 自然语言规则 | `app/services/candidate_selection.py` 的 `del_candidates` | 拼进 LLM 提示词判断是否 `retain=1`；LLM 异常时保守保留，并把降级依据写入「过滤结果」；返回结构异常按排除处理并同样记录 |
| `通用知识` | 键名字符串 | `app/services/qa_matching.py` 的 `match_qa` | 收集候选的键并从 `app/resources/general_knowledge.py` 的 `GK` 取业务常识文本，注入 LLM 唯一匹配提示词 |
| `attachment_exists` | `true` / `false`（`tests/manual/look_data.py` 的 7 条样例中 3 条带有该键；缺省按 `False` 处理） | `app/services/answer_generation.py` | 决定 SOP 提示词是否要求末尾附加「见附件」；同时写入 `GraphState.attachment_exists` 供 `attachment_judge` 事件判断 |

### 二、数据治理属性（`tests/manual/look_data.py` 样例可见，当前代码未按名消费）

| 字段 | 样例值 | 说明 |
| --- | --- | --- |
| `生效时间` | `1781061897182`（毫秒时间戳） | 知识生效时间 |
| `归属地市` / `知识归属地市` | `"全省"` | 知识适用地市 / 归属 |
| `知识级别` | `"省级"` | 知识层级 |
| `一级分类` / `二级分类` | `"宽带业务"` / `"宽带办理与维护"` | 业务分类 |

> 区域过滤不是读这些字段，而是由检索请求的 `region_nums`（含 `999` 全省）交给中间件处理。上表字段目前只在样例数据中可见，若后续要参与过滤，请在本文件登记并在 `metadata.py` 增加解析函数。

### 三、对外事件的口径

`app/services/get_similar_qa.py` 组装 `SearchResultItem` 时把 `metadata` 固定置为 `{}`，`similarity_score` / `distance` / `source` 也置空值；即 `POST /getSimilarQA` 与 `/ask` 的 `get_similar_qa` 事件不向外暴露 metadata。

`SearchResultItem`（`models.py`）字段与组装口径：`id`（取 `retrieved_qa` 中对应 `access_key`；无对应项时跳过该候选）、`file_id=""`、`file_path=""`、`text=<candidate_qa.question>`、`content=<candidate_qa.answer>`、`metadata={}`、`similarity_score=0.0`、`distance=0.0`、`source=""`；`SearchResponseData` 字段为 `query` / `results` / `total` / `search_time_ms`。


## 下游消费点一览

| 消费方 | 读取的字段 / 派生值 | 效果 |
| --- | --- | --- |
| `app/services/rule_match.py` | `关键匹配`、`停止匹配`；`spec_query` 的固定 ID 规则文本 | 规则过滤 |
| `app/services/candidate_selection.py` | `过滤规则` | LLM 保留判断 |
| `app/services/qa_matching.py` | `通用知识`、`查询sql/接口`、`多接口`、`跳转` | 注入业务常识、置 `needs_info_query` / `is_multi_api` / `needs_redirection` |
| `app/services/stuff_matched_qa.py` | 同上（历史快捷询问路径） | 同上 |
| `app/data_acquisition/party_interfaces/info_query.py` | `extract_full_code(metadata)` 的结果 | 分派 zc / nk / 多接口，回填 `ref_info` 与 `api_code` |
| `app/services/answer_generation.py` | `attachment_exists`、派生 `api_code` | 附件话术、`api_code_extend` 日志、`formTable`（`YESY_ZJYEBD` → answerType 2，`baoyuefei` → answerType 3） |
| `app/workflow/routing.py` | 上述布尔状态 | 决定 `info_query` / `multi_api` / `redirection` 分支 |

## 维护约定

- 新增 metadata 键：先在本表登记「字段 / 形态 / 读取位置 / 作用」，再在 `metadata.py` 增加解析函数；不要在业务服务里散落 `metadata.get("新键")`。
- B 侧只允许通过 `metadata.extract_full_code` 取接口编码，不得直接解析 `查询sql/接口` 字符串。
- 检索实现与协议模型只存在于本模块，引用方直达 `app/data_acquisition/vector_retrieval/`。
