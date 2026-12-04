# 架构说明

## 分层

| 层 | 目录 | 职责 | 允许依赖 |
| --- | --- | --- | --- |
| 接入层 | `app/api` | 参数校验、状态构造、SSE 响应 | workflow / domain |
| 编排层 | `app/workflow` | 图装配、分支决策、节点横切逻辑 | services / core / domain |
| 业务层 | `app/services` | 检索、匹配、查询、生成等具体算法 | infrastructure / core / domain |
| 基础设施层 | `app/infrastructure` | Redis、GBase、MinIO、HTTP、文件与号码工具 | core |
| 领域层 | `app/domain` | `GraphState` 与跨层复用的数据模型 | 无 |
| 核心层 | `app/core` | 配置、依赖容器、日志、统一话术 | 无 |

`AppContext` 是唯一的装配点：18 个服务、两个 LLM 客户端、Redis/GBase/HTTP 连接
在 `AppContext.__post_init__` 中集中构造，由 FastAPI `lifespan` 创建并挂到 `app.state`，关闭时统一释放。
节点依赖由 `make_node(spec, ctx, debug=...)` 闭包注入。

## 一次请求的链路

```mermaid
flowchart TD
    A[POST /ask] --> B[initial_state 构造完整状态]
    B --> C[skip_connection]
    C --> D{有历史 / 已有答案?}
    D -->|历史| E[stuff_matched_qa]
    D -->|已有答案| Z[answer_generation]
    D -->|否| F[is_spec_answer]
    F --> G[attachment_data_extract]
    G --> H[preprocess_query]
    H --> I[rag_query]
    I --> J[candidate_select]
    J -->|仅查相似| K[get_similar_qa]
    J -->|有候选| L[qa_match]
    L --> M{需要数据 / 多接口 / 重定向?}
    M -->|查询| N[info_query]
    N -->|is_multi_api| O[multi_api]
    N -->|否| Z
    M -->|直接回答| Z
    Z --> P[attachment_judge]
    K --> Q[END]
    P --> Q
    O --> R[redirection 或 END]
    E --> M
```

完整分支以 `app/workflow/routing.py` 的边表为准；`stuff_matched_qa` 与 `qa_match`
共用同一个 `after_matched` 决策函数。

实际的分支口径（`app/workflow/routing.py`：9 条条件边、6 条静态边）：

| 源节点 | 决策函数 | 目标节点 |
| --- | --- | --- |
| `skip_connection` | `after_skip_connection` | `is_spec_answer` / `stuff_matched_qa` / `answer_generation` |
| `stuff_matched_qa` | `after_matched` | `redirection` / `info_query` / `troubleshoot` / `multi_api` / `answer_generation` |
| `is_spec_answer` | `after_is_spec_answer` | `attachment_data_extract` / `answer_generation` |
| `attachment_data_extract` | `after_attachment_data_extract` | `preprocess_query` / `answer_generation` |
| `rag_query` | `after_rag_query` | `candidate_select` / `answer_generation` |
| `candidate_select` | `after_candidate_select` | `qa_match` / `answer_generation` / `get_similar_qa` / `troubleshoot` |
| `qa_match` | `after_matched` | `redirection` / `info_query` / `troubleshoot` / `multi_api` / `answer_generation` |
| `info_query` | `after_info_query` | `multi_api` / `answer_generation` |
| `multi_api` | `after_multi_api` | `redirection` / `END` |

静态边：`preprocess_query → rag_query`、`answer_generation → attachment_judge`、
`get_similar_qa → END`、`redirection → END`、`attachment_judge → END`、`troubleshoot → END`。

## 节点横切逻辑

每个节点只声明一个 `NodeSpec`：

```python
NodeSpec(
    name="qa_match",
    handler=handlers.qa_match,          # (state, ctx) -> 状态补丁
    emit=(...),                         # 需要随 logs 事件输出的字段
    on_error={...},                     # 失败时的状态补丁
    error_prefix="QA匹配失败",
)
```

`make_node` 统一负责：processing 事件、计时、`node_durations`/`total_duration` 累计、
结果事件、异常兜底与错误日志。同名节点重复执行以 `#2/#3…` 记录，无次数上限。

## 扩展点

- **加节点**：写 handler → 加一条 `NodeSpec` → 在 `routing.py` 补边；无需新建文件。
- **换实现**：在 `AppContext.__post_init__` 替换服务构造，节点代码零改动。
- **换配置源**：修改 `Settings`（如接入配置中心），其余层不感知。
- **加外部服务**：在 `app/infrastructure` 增加客户端并纳入 `AppContext.aclose()`。
