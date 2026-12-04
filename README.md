# 小信知识问答系统

基于 **FastAPI + LangGraph** 的智能客服问答服务，采用分层架构组织工作流编排与业务服务。

## 目录结构

```
xiaoxin_kqs/
├── app/
│   ├── main.py                  # create_app() 工厂：只组装
│   ├── api/                     # HTTP 契约：schemas.py / routes.py
│   ├── core/                    # settings / context / logging / messages
│   ├── domain/                  # GraphState / 复用的 Pydantic 模型
│   ├── workflow/                # graph / routing / nodes / handlers / tracking
│   ├── services/                # 18 个业务服务（实现保留，命名去冗余）
│   ├── infrastructure/          # Redis / GBase / MinIO / HTTP / 解析工具
│   └── resources/               # 通用知识等静态数据
├── tests/                       # 50 个纯逻辑单元测试（无需外部服务）
│   └── manual/                  # 需外部服务的手动连通性 / 冒烟脚本
├── pyproject.toml
├── .env                         # 随包交付，原仓库真实值 + 回填参数，可直接运行
└── .env.example                 # 字段模板，用于换环境时对照
```

`tests/manual/` 由 pytest 的 `norecursedirs` 排除，不会被误收集去连真实服务。
原分散在 docs 目录中的架构说明、实现对照与迁移清单，其必要内容已全部并入本文件，
仓库不再保留 docs 目录。

## 快速开始

运行环境：Python >= 3.11（`pyproject.toml` 的 `requires-python`），依赖由
`pip install -e ".[dev]"` 安装。

```bash
pip install -e ".[dev]"
uvicorn app.main:app --host 0.0.0.0 --port 23333
```

`.env` 已随包提供并填好，直接起服务即可；换环境时对照 `.env.example` 改对应行。
其中 `PROD_USER_INFO_API_URL` / `BILL_USER_INFO_API_URL` 在原 `.env` 里就是空的，
文件内已加注释标出，按需补上端点。

> 服务依赖外部 LLM、Redis、GBase、MinIO 与 RAG 服务。启动时会校验必填配置，
> 缺失会以明确的错误信息阻断，而不是在运行中途抛出 `KeyError`。

### 启动前置与顺序

服务为单进程 FastAPI 应用，由 `uvicorn app.main:app` 启动。`lifespan` 内依次执行
`Settings.validate()` 与 `AppContext.startup()`：前者校验必填配置，后者建立 GBase
连接池并按 `WARMUP_ON_STARTUP` 调用两个 LLM 客户端各一次。启动前需保证以下上游可达：
两个 LLM 端点（`INT_LLM_BASE_URL` / `ANS_LLM_BASE_URL`）、Redis（`REDIS_HOST` / `REDIS_PORT`）、
GBase（`GBASE_HOST` / `GBASE_PORT`）以及 `RAG_SERVICE_URL` 等外部服务端点。配置缺项时
`validate()` 以 `RuntimeError` 阻断启动；上游不可达时 `AppContext.startup()` 的 GBase
建连或 LLM 预热抛出异常，同样使启动失败。启动成功的判定信号：`GET /health` 返回
`{"status":"healthy","service":"knowledge-qa-system"}`。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/ask` | 流式问答（SSE，逐节点推送 logs / 结果事件） |
| `POST` | `/getSimilarQA` | 相似问题检索，返回 `SearchResponseData` |
| `GET` | `/health` | 健康检查 |

请求与响应形状：

- `POST /ask` 请求体为 `QuestionRequest`：`question`（必填）、`history_id`、`file_id_list`、
  `attachment`、`create_time`、`userId`（别名，对应内部 `user_id`）、`region_num`、
  `include_999`（默认 `True`）、`session_id`。响应为 `text/event-stream`，每条事件一行
  `data: {json}`；事件 `type` 包括 `messages`、`logs`、`answer_chunk`、`attachment_judge`、
  `get_similar_qa`、`redirection`、`tool_monitor`，流以 `data: [DONE]` 结束。
- `POST /getSimilarQA` 请求体为 `SearchRequest`（`query` 必填、`region_num` 可选），
  响应模型 `SearchResponseData`：`query` / `results` / `total` / `search_time_ms`。
- `GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`。

`/ask` 的对外字段为 `userId`（`Field(alias="userId")`），内部字段为 `user_id`；
`QuestionRequest.model_config` 启用 `populate_by_name=True`。

## 配置约定

- 所有环境变量只在 `app/core/settings.py` 读取，业务代码不调用 `os.getenv`。
- `.env` 的 32 个键取自原仓库原值；另补齐 13 个键：原先写死在 `gbase.py` /
  `config.py` 里的 GBase 连接参数、两个文档解析 URL，以及若干原本走代码默认值的
  运行参数。当前代码不再内嵌这些值，因此这一步是**启动必需**，
  `Settings.validate()` 实测 0 缺项。
- `.idea/` 不再进入仓库；`.env.example` 作为换环境时的字段模板保留。

补齐的 13 个键按来源划分：

| 来源 | 回填的键 | 说明 |
| --- | --- | --- |
| `gbase.py` 的 `AsyncGbaseDB2` | `GBASE_HOST/PORT/USER/PASSWORD/DB` | 原 main 通过 `get_asyncDB2("opera")` 使用；备用库参数以注释留在 `.env` 末尾 |
| `config.py` 的默认值 | `VLM2MD_URL` / `FILE2MD_URL` | 两个文档解析服务地址 |
| `config.py` 的默认值 | `API_HOST` / `API_PORT` / `CONFIDENCE_THRESHOLD` / `INT_LLM_TEMPERATURE` / `ANS_LLM_TEMPERATURE` | 原先靠代码兜底，现显式化 |
| 新增开关 | `WARMUP_ON_STARTUP=true` | 等价于原 lifespan 固定执行的 LLM 预热 |

原 `.env` 的 32 个键值一字未改；含 `#` 等特殊字符的值已正确加引号，`dotenv`
实测可完整解析，共 45 个键。

必填配置与缺失行为（`Settings.validate()` 逐项检查，缺一即在启动阶段抛
`RuntimeError`）：

| 键组 | 检查内容 | 缺失行为 |
| --- | --- | --- |
| `INT_LLM_*` / `ANS_LLM_*` | `BASE_URL` / `API_KEY` / `MODEL_NAME` 三者非空 | 阻断启动 |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | 两者非空 | 阻断启动 |
| `GBASE_USER` / `GBASE_PASSWORD` | 两者非空 | 阻断启动 |

其余键在 `Settings` 中均带默认值，缺失不阻断启动（`validate()` 仅检查上表三组）。
上述上游地址与凭据属外部依赖，由部署环境提供；本文档不列取值，获取渠道与责任人
由部署方填写：`[待填写]`。

## 架构与工作流

### 分层与依赖

| 层 | 目录 | 职责 | 允许依赖 |
| --- | --- | --- | --- |
| 接入层 | `app/api` | 参数校验、状态构造、SSE 响应 | workflow / domain |
| 编排层 | `app/workflow` | 图装配、分支决策、节点横切逻辑 | services / core / domain |
| 业务层 | `app/services` | 检索、匹配、查询、生成等具体算法 | infrastructure / core / domain |
| 基础设施层 | `app/infrastructure` | Redis、GBase、MinIO、HTTP、文件与号码工具 | core |
| 领域层 | `app/domain` | `GraphState` 与跨层复用的数据模型 | 无 |
| 核心层 | `app/core` | 配置、依赖容器、日志、统一话术 | 无 |

分层依赖方向：`api → workflow → services → infrastructure / domain → core`，
下层不反向依赖上层。`AppContext` 是唯一的装配点：18 个服务、两个 LLM 客户端、
Redis/GBase/HTTP 连接在 `AppContext.__post_init__` 中集中构造，由 FastAPI `lifespan`
创建并挂到 `app.state`，关闭时统一释放。节点依赖由 `make_node(spec, ctx, debug=...)`
闭包注入。

### 一次请求的链路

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
共用同一个 `after_matched` 决策函数。实际的分支口径（9 条条件边、6 条静态边）：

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

### 节点横切逻辑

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

### 扩展点

- **加节点**：写 handler → 加一条 `NodeSpec` → 在 `routing.py` 补边；无需新建文件。
- **换实现**：在 `AppContext.__post_init__` 替换服务构造，节点代码零改动。
- **换配置源**：修改 `Settings`（如接入配置中心），其余层不感知。
- **加外部服务**：在 `app/infrastructure` 增加客户端并纳入 `AppContext.aclose()`。

## 设计与实现说明

### 动机与结构迁移

原实现的主要问题：18 个模块级全局单例被节点反向 import；15 个节点文件重复同样的
import / 装饰器 / `try-except` / 兜底文案；`graph.py` 内嵌 9 个路由函数且两份判断逐字重复；
两个接口各手写一份 30 字段初始状态并漏掉 `history_id` / `minimal_question` / `access_key`；
兜底话术散落 13 处；`gbase.py` 内嵌数据库 IP / 账号 / 密码；`.idea/` 入库、无
`pyproject.toml` 与根 `.gitignore`；`tracked_node` 用 A~Z 后缀把重复节点限制在 26 次。

结构迁移对照（逐文件映射不再单独保留）：

```
app/core/config.py + dependencies.py + llm_clients.py
        → core/settings.py + core/context.py + core/logging.py + core/messages.py
app/models/schemas.py（死代码）+ rag_service.py 内的模型 → domain/models.py
app/workflow/state.py → domain/state.py（新增 initial_state 工厂）
app/workflow/nodes/*.py（15 个）→ workflow/handlers.py + workflow/nodes.py
app/utils/tracked_node.py → workflow/tracking.py
app/utils/** → app/infrastructure/**（含命名规整）
app/core/general_knowledge.py → app/resources/general_knowledge.py
my_test_unit/** → tests/**（纯单元测试）+ tests/manual/**（需外部服务的手动脚本）
.idea/ → 删除；.env → 保留并补齐 13 个键；新增 .env.example / .gitignore / pyproject.toml / README.md
```

`*_service.py` 后缀与 `multiAPI_service.py` 等命名已去冗余；原随包提供的架构说明与
实现对照文档已并入本 README。业务实现逐文件迁移，未丢弃任何算法，也未凭空补写业务逻辑。

### 关键重写

- **`settings.py`**：唯一环境变量读取点，按 `INT_LLM / ANS_LLM / REDIS / MINIO / GBASE`
  分组返回不可变配置对象；`validate()` 在启动前集中报缺项。属性名与历史调用点一致，
  业务代码只需把 `config` 改成 `settings`。
- **`context.py`**：`AppContext` 一次性装配全部依赖，`startup()` 建连与预热，
  `aclose()` 按序释放 HTTP / Redis / GBase；移除 import 即产生副作用的全局单例。
- **`initial_state()`**：两个接口共用一份完整状态，补齐原先缺失的
  `history_id`、`minimal_question`、`access_key` 等键，消除隐性 `KeyError`。
- **`nodes.py` + `tracking.py`**：节点差异全部数据化（`emit` / `on_error` / `error_prefix`），
  计时、事件、异常兜底只实现一次；重复节点改用 `#2/#3…` 无上限计数。
- **`routing.py`**：9 段路由收敛成 8 个小函数 + 一张含 9 条记录的 `CONDITIONAL_ROUTES` 边表，
  两份重复判断合并为 `after_matched`；`graph.py` 由 275 行改为声明式装配，
  且不再有模块级 `compiled_workflow`。
- **`messages.py`**：13 处兜底文案统一为 4 个常量；`answer_generation.py` 中 4 处
  字面量也改为引用 `OUT_OF_SCOPE`。
- **`api/schemas.py`**：内部字段统一 `snake_case`，用 `alias="userId"` 保持对外兼容。
- **`gbase.py` / `redis_client.py` / `rag.py` / `base_llm.py`**：凭据改为注入、
  单例魔法改为显式实例、数据模型移到领域层、客户端可注入以便测试。

### 工程化补齐

- 新增 `pyproject.toml`（依赖、pytest / ruff 配置）、`.gitignore`、`.env.example`。
- 新增 5 个测试文件共 **50 个纯逻辑用例**：状态工厂、配置校验、话术与凭据回归、
  分支决策、节点规格表与图编译，全部不依赖外部服务。
- 原 `my_test_unit/` 中需要外部服务的脚本统一收进 `tests/manual/`，
  由 `norecursedirs` 排除，避免 pytest 收集时误连服务。
- 用 ruff 清理历史代码里 22 个 F 级问题（未使用导入、无效 f-string、未使用变量），
  并修正新写核心层的 7 处超长行；语义不变。

### 等价性与边界

**保持等价**：18 个业务服务的算法实现逐文件迁移，仅做模块路径、配置对象、
兜底常量与未使用导入的机械清理；工作流节点顺序、分支条件、SSE 事件字段、
接口路径与响应结构不变。

**刻意改进的行为**：

- 初始状态补齐缺键（原 `skip_connection` 在无 `history_id` 的相似检索请求上会撞 `KeyError`）。
- 兜底话术统一（原 1~3 个感叹号差异收敛为同一句）。
- 节点异常由 `make_node` 统一捕获，不再各自吞掉堆栈。
- `GraphState` 改为 `total=False`，与 LangGraph「节点只返回部分字段」语义一致。
- `stream_options` 显式放入 `model_kwargs`，消除新版 `langchain-openai` 的启动告警。

**未改动**：各服务内部的提示词、阈值、外部接口调用方式与重试逻辑。
服务层仍有部分自建 `httpx.AsyncClient`；已在 `infrastructure/http.py` 提供共享工厂
并由 `RAGService` 先行接入，其余服务可按同样方式逐步收编（不影响本次等价性）。

### 后续建议（按收益排序）

1. 为 18 个服务的纯函数（规则匹配、号码处理、参数拼装）补契约测试，
   把长函数 `info_query.py`（655 行）、`skip_connection.py`（511 行）按
   「编排 / 请求 / 解析」拆分。
2. 收编剩余的自建 HTTP 客户端，统一超时与重试策略。
3. 引入 CI：`ruff check` + `pytest` + `compileall`，避免 `.idea/` 与缓存文件再次入库。
4. 补上两个原为空的用户信息端点，跑一次真实 HTTP 端到端冒烟。

## 验证

```bash
python -m compileall -q app tests                 # 全量语法检查
pytest -q                                        # 50 个纯逻辑单元测试
ruff check . --select F                          # 错误级静态检查
ruff check app/core app/domain app/workflow app/api app/main.py --select E,F
```

判定标准：`pytest -q` 以 `50 passed` 结束；`ruff check` 以 `All checks passed!` 结束；
`compileall` 静默且退出码为 0 即通过。这三项不依赖外部服务；`tests/manual/` 下的脚本
需在上游全部可达后手动执行。以上四项在交付前均已实际跑通。

交付前的完整验证结果：

| 检查 | 结果 |
| --- | --- |
| `python -m compileall -q app tests` | 通过 |
| `pytest -q` | **50 passed**（8.43s） |
| `ruff check . --select F` | All checks passed |
| `ruff check 重写核心层 --select E,F` | All checks passed |
| 全量模块导入（52 个 `app.*` 模块） | 0 失败、0 UserWarning |
| `.env` 经 `dotenv` 解析 + `Settings.validate()` | 45 个键全部可读、0 缺项 |
| LangGraph 真实编译 | 15 个节点全部注册 |
| 内部 `app.*` import 存在性 / 旧路径残留 | 0 / 0 |
| handlers 调用的 19 个服务方法与类定义比对 | 0 处不一致 |
| 真实 HTTP 端到端请求 | **未执行**：依赖外部 LLM / Redis / GBase / MinIO / RAG 服务 |
