# 小信知识问答系统

基于 FastAPI + LangGraph 的智能客服问答后端。**本 README 是项目唯一的部署与架构口径来源**；运行细节见 `run.sh help`，模块契约见 `app/data_acquisition/` 下各 README。

## 项目概述

「检索 + 匹配 + 业务数据查询 + 流式生成」的客服问答服务：接收自然语言问题（可带附件、历史会话 ID、区域编号），经 LangGraph 状态机编排，返回供前台客服直接使用的回复。仓库不含前端、向量检索服务本体、LLM 服务与业务数据库，这些均由 `*_URL` 与凭据键指向外部上游。

一次请求：`app/api/routes.py` 把请求体转成 `initial_state()` 的 `GraphState`（33 键，`total=False`）；`app/workflow/graph.py` 在 lifespan 中把 14 个 `NodeSpec`、9 条条件边与 5 条静态边编译成 `CompiledStateGraph`，入口为 `skip_connection`；`handlers.py` 描述「算什么」，`tracking.make_node` 统一计时、`logs`/`messages` 事件与异常兜底；业务算法在 `app/services/`，两类取数按来源落在 `app/data_acquisition/`，外部连接在 `app/infrastructure/`。

GraphState 的 33 键按 `app/domain/state.py` 分组（`initial_state()` 覆盖全部键）：请求上下文 `history_id` / `file_id_list` / `user_id` / `create_time` / `session_id` / `cached_phone` / `region_num` / `include_999` / `just_get_similar_qa` / `access_key`；问题与抽取结果 `current_node` / `original_question` / `additional_info` / `cleaned_question` / `minimal_question` / `extracted_info`；检索与匹配 `retrieved_qa` / `candidate_qa` / `matched_qa` / `last_matched_qa`；分支控制 `needs_redirection` / `redirection_uri` / `needs_info_query` / `zc_query_parameter` / `nk_query_parameter` / `after_info_query` / `is_multi_api`；输出与观测 `final_answer` / `attachment_exists` / `show_attachment` / `error` / `node_durations` / `total_duration`。

核心能力：历史会话状态恢复、附件内容抽取、问题清洗与要素抽取、RAG 检索与规则过滤、LLM 候选筛选与 QA 匹配、按 metadata 触发用户信息查询或多接口、跳转、LLM 流式答案生成与附件展示判断。

## 目录结构

```
xiaoxin_KQS/
├── app/
│   ├── main.py            # create_app() 工厂：只组装
│   ├── bootstrap.py       # AppContext：唯一装配点（应用生命周期）
│   ├── api/               # HTTP 契约：schemas / routes
│   ├── core/              # settings / llm_call_config / deadline / context / logging / tracing / messages
│   ├── domain/            # GraphState、名称、规则与参数纯函数、展示策略
│   ├── workflow/          # graph / routing / nodes / handlers / tracking
│   ├── services/          # 业务算法：匹配 / 候选 / 生成 / 流式输出
│   ├── agents/            # 多接口分支的 Agent 能力域（独立处理链路）
│   ├── data_acquisition/  # vector_retrieval（A）/ party_interfaces（B）
│   ├── infrastructure/    # Redis / MinIO / HTTP / 文件与号码工具
│   │   └── llm/           # 客户端 / 配额 / 缓存 / 熔断 / 策略 / 结构化校验
│   └── resources/         # 通用知识等静态数据
├── tests/                 # 纯逻辑单测（无需外部服务）
│   └── manual/            # 需外部服务的手动连通性脚本，不进 pytest 收集
├── scripts/               # check_lock.py / relock.sh
├── deploy/                # 编排接入示例（单实例约束 / readinessProbe 指向 /ready）
├── pyproject.toml
├── requirements.lock.txt / requirements-dev.lock.txt
├── Dockerfile             # 运行时 + 依赖载体（源码由 -v 挂载）
├── run.sh                 # 一键运行
├── .env / .env.example    # 71 键，键集合一致
└── .dockerignore
```

依赖方向单向：`api → workflow → services/agents → data_acquisition/infrastructure → core/domain`。`core` 只放被各层复用的底层能力与配置数据结构，不反向依赖任何能力域；`bootstrap.py` 放在 `app` 顶层正是因为它需要认识并组装所有层。

## 运行与部署

### 快速开始

Python >= 3.11（镜像用 3.12-slim），本地开发可用 `pip install -e ".[dev]"`；需要版本组合与镜像完全一致时改用锁文件同步：

```bash
pip install -e ".[dev]"                  # 按 pyproject 声明范围解析
# 或：uv pip sync requirements-dev.lock.txt   # 公共包版本与镜像锁一致，另含 dev 依赖
uvicorn app.main:app --host 0.0.0.0 --port 23333
```

`.env` 随包提供；本机地址通过 `SELF_HOST` 注入。外部固定地址（LLM / GBase / ZC 等）与凭据按 `.env.example` 对照填写。

### 依赖与锁文件

`pyproject.toml` 声明兼容范围（每项有上下界），精确版本由两份锁文件固定，均带 sha256 hash，Docker 用 `--require-hashes` 按锁安装。修改依赖表后：

```bash
./scripts/relock.sh          # 重生成两份锁文件
python scripts/check_lock.py # 离线校验声明与锁一致
```

`check_lock.py` 由 `./run.sh build` 的构建前置步骤调用；`relock.sh` 末尾也自动跑一次。

### 启动前置与顺序

单进程 FastAPI 应用。`lifespan` 依次执行 `Settings.validate()` 与 `AppContext.startup()`：前者校验必填配置并按 `RuntimeError` 阻断启动；后者**非阻断地**建立 GBase 连接池并按 `WARMUP_ON_STARTUP` 并发预热 INT / ANS 两组 LLM 端点各一次。启动期仅访问 GBase 与这两个 LLM 端点；Redis、MinIO、RAG 等其余上游在请求期按需访问。上游抖动只记日志并登记到 `startup_degraded`，`/health` 仍只表示进程存活，容器不会被误重启。

启动成功信号：`GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`。

### Docker 常驻

镜像只提供 Python 运行时、时区与按锁安装的依赖层；**实际运行的 `app/`、`.env`、`logs/` 全部由 `-v <项目根>:/app` 提供**，不带 `-v` 直接跑会因找不到 app 包而失败（预期行为）。

```bash
./run.sh build    # 从 Dockerfile 构建 xiaoxin-kqs:src 并启动（联网开发态）
./run.sh          # 用已导入的镜像 xiaoxin-kqs:v2 启动（镜像需部署方提前导入）
```

固定约束：`--user "$(id -u):$(id -g)"`、`--security-opt seccomp=unconfined`、整个项目目录挂载到 `/app`。`run.sh` 启动前以运行者身份 `mkdir -p logs`，供 loguru 写 `/app/logs/app.log`；容器暴露 23333，内置 HEALTHCHECK 轮询 `/health`。

镜像构建时把 `requirements.lock.txt` 的 sha256 写进 `/opt/kqs/lock.sha256`；`./run.sh` 启动前比对镜像内摘要与挂载卷的锁文件，不一致会告警（改过依赖请 `./run.sh build`，或导入匹配锁的交付镜像），避免「新源码 + 旧依赖层」的隐性错配；`SKIP_LOCK_CHECK=1` 可跳过该检查。

配置注入：`app/core/settings.py` 以 `load_dotenv(BASE_DIR / ".env", override=False)` 读取 `/app/.env`，已注入的环境变量优先。推荐挂载方式；`docker run --env-file .env` 会把 `${SELF_HOST}` 当字面量且随包 `.env` 有 1 个带引号的值，故不推荐。

### 换服务器：SELF_HOST

本机上游地址（Redis / RAG / xxa / doc2md 所在宿主机）由 `.env` 中 8 处 `${SELF_HOST}` 引用，由 `run.sh` 注入部署机 IP；容器内 `localhost` 指向容器自身，不能写 `127.0.0.1`。`MINIO_HOST` 是外部固定上游，写死实际 IP、不参与插值，`validate()` 会拒绝其 `${SELF_HOST}` 占位与空值。其余外部上游（大模型、GBase、ZC 规则）不随部署机变化。

优先级：**显式 `SELF_HOST=<IP>`（`-e` / `export`）> `.env` 填值 > `run.sh` 自动探测**（`ip -4 route get 1.1.1.1` 的 src > `hostname -I`）。`Settings.validate()` 在启动期检查残留 `${`、空值或 `http://:port/...`，不会带病运行到请求期。自动探测全部失败时 `./run.sh` 报错退出并提示 `SELF_HOST=<IP> ./run.sh`（`run.sh` 的 `start_container`）。

| 场景 | 操作 |
| --- | --- |
| 常规（推荐） | 把 `.env` 的 `SELF_HOST` 留空后 `./run.sh`，自动探测新机器 IP |
| 交付态 `SELF_HOST` 留空 | 默认态，无需改动；`run.sh` 自动探测新机器 IP 并注入 |
| 手动给 `.env` 填了值 | 换服务器需更新该行（或清空走自动探测）；与探测值不一致时 `run.sh` 会告警 |
| 多网卡 / 探测不准 | `SELF_HOST=<部署机IP> ./run.sh` |
| 手动 `docker run` | 加 `-e SELF_HOST=<部署机IP>` |
| 本地 uvicorn | `export SELF_HOST=<部署机IP>` 后启动 |

上游服务需监听 `0.0.0.0`（或部署机 IP）。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/ask` | 流式问答（SSE，逐节点推送事件） |
| POST | `/getSimilarQA` | 相似问题检索，返回 `SearchResponseData` |
| GET | `/health` | 存活探针，不探测外部依赖 |
| GET | `/ready` | 就绪探针：GBase / Redis 实时 probe + 启动期降级快照 + 治理状态 |

`/ask` 请求体 `QuestionRequest`：`question` 必填，另有 `history_id`、`file_id_list`、`attachment`、`create_time`、`userId`（别名，内部 `user_id`）、`region_num`、`include_999`（默认 True）、`session_id`。响应为 `text/event-stream`，事件 `type` 包括 `messages`、`logs`、`answer_chunk`、`attachment_judge`、`redirection`、`formTable`，以 `data: [DONE]` 结束。长时间无节点事件时发 `: keep-alive` 注释行（15s）保活。

事件形状：`messages` 含 `type / current_node / node_state / output / request_id`；`logs` 含 `type / current_node / node_duration / total_duration / request_id` 及 `NodeSpec.emit` 声明的状态字段；`answer_chunk` 含 `type / current_node / content / request_id`；`formTable` 含 `type / answerType / content`。事件恒定写入 LangGraph custom stream，由 `/ask` 与 `/getSimilarQA` 以 `stream_mode="custom"` 消费；`request_id` 与响应头 `X-Request-ID`、所有 loguru 日志一致。

补充形状：`attachment_judge` 含 `type / access_key / show_attachment`；`redirection` 的 service 侧含 `type / access_key / cached_phone / redirection_uri / session_id`、tool 侧含 `type / tool_name / input_args`；`get_similar_qa` 含 `type / search_results`（形状构造见 `app/core/stream_events.py`）。

`logs` 另有两类形状：`emit_processing(writer, "logs", ...)`（`candidate_select` / `get_similar_qa` 的过程日志，以及 `is_spec_answer` 命中停止匹配关键词时的回传日志）发 `type / current_node / node_state / output / request_id`；`logs_content_event`（`app/agents/event_adapter.py` 把 agent 分支 `tool_monitor` / `redirection` 转成 logs 事件）发 `type / current_node / content / request_id`。

`/getSimilarQA` 从 custom stream 取 `get_similar_qa` 事件的 `search_results` 作为 `results`（`app/api/routes.py` 的 `_collect`）。

`/getSimilarQA` 请求体 `SearchRequest`（`query` 必填、`region_num` 可选），响应 `SearchResponseData`：`query / results / total / search_time_ms`。`/ready` 返回 `checks`、`startup.degraded`、`llm_rate_limit`、`agent_governance`、`llm_governance`、`llm_cache` 几类 stats；`llm_governance` 按端点标签给出各唯一治理状态机的 stats 与 `stale`（超期未成对票据数，只观测不自动结算）。编排系统应把它配成 readinessProbe，否则上游不可达的实例仍会接流量，见 `deploy/README.md` 与 `deploy/compose.example.yaml`。

`/ready` 就绪返回 200 与 `{"status": "ready", ...}`，未就绪返回 503 与 `{"status": "degraded", ...}`；`AppContext` 未初始化时返回 503 与 `{"status": "not_ready", ..., "reason": "AppContext 尚未初始化"}`；`status` 与 `service` 字段同在上述 JSON 中（`app/api/routes.py`）。运维确认治理票据异常时可显式调用 `GET /ready?settle_stale=1` 触发回收，响应多带 `stale_settled` 计数；不带该参数时 `/ready` 无副作用、形状不变。

## 配置约定

**应用主体的环境变量只在 `app/core/settings.py` 读取**，业务代码不调用 `os.getenv`；`tests/manual/llm_connectivity.py` 与 `sql_api_connectivity.py` 例外。`.env.example` 是换环境时的字段模板，键集合与随包 `.env` 一致：**共 71 键（含 `SELF_HOST`），其中 65 项必用 + 6 项 `*_LLM_FALLBACK_*` 可选**（INT/ANS 各 3 项，留空即不启用）。`Settings` 对未提供的键使用 `app/core/settings.py` 内声明的默认值。

### 必填与缺失行为

| 键组 | 检查内容 | 缺失行为 |
| --- | --- | --- |
| `INT_LLM_*` / `ANS_LLM_*` | `BASE_URL` / `API_KEY` / `MODEL_NAME` 三者非空 | `validate()` 报缺项，lifespan 阻断启动 |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`、`GBASE_USER` / `GBASE_PASSWORD` | 两者非空 | 同上 |
| 本机地址占位符、`MINIO_HOST` 固定地址 | 残留 `${` / 空值 / `http://:port/...` | 同上 |

### 模型端点：ANS 与 EXEC 合并

**`ANS_LLM` 同时服务「普通答案生成」与「多接口 Executor Agent」两条链路**：同一个模型端点（`base_url` / `api_key` / `model_name` / `temperature`）、同一份 `LLM_CALL` 调用策略、同一份额度 / 缓存 / 熔断实例。合并的是模型与调用配置，**不是处理逻辑**：

- `answer_llm` → `AnswerGenerationService` → `LLMService.invoke_stream`（普通生成链路）
- `exec_llm` → `ExecutorAgentRunner` → `create_agent` + `GovernanceMiddleware`（Agent 链路）

两者仍是两个 `LLMService` 实例，但共享 `answer_breaker` 与同一个 `CallGovernor`，同一端点不会出现分裂的熔断状态；备用端点由 `ANS_LLM_FALLBACK_*` 提供，两条链路各持一个 `LLMService`，Agent 备用链路挂独立 breaker 与独立 `CallGovernor`。`Settings.EXEC_LLM` 是 `ANS_LLM` 的别名，没有独立的 `EXEC_LLM_*` 配置键组。

### 调用策略（`LLM_CALL`，非凭据）

定义落在 `app/core/llm_call_config.py`（配置领域的纯数据结构），由 `AppContext` 注入所有 LLM 客户端；INT / ANS 两组端点共用一份，因此两条回答链路的超时、限流、缓存、熔断口径天然一致。

| 键组 | 默认值 |
| --- | --- |
| 服务运行 | `API_HOST`(0.0.0.0)、`API_PORT`(23333)、`WARMUP_ON_STARTUP`(true) |
| 意图 / 答案 LLM 温度 | `INT_LLM_TEMPERATURE`(0.1)、`ANS_LLM_TEMPERATURE`(0.1)；缺失时使用代码内默认值，不阻断启动 |
| 传输层 | `LLM_TIMEOUT`(60)、`LLM_STREAM_READ_TIMEOUT`(60)、`LLM_MAX_RETRIES`(2)、`LLM_RETRY_BACKOFF_BASE`(0.5)、`LLM_RETRY_BACKOFF_MAX`(8)、`LLM_RETRY_JITTER`(0.25)、`LLM_MAX_TOKENS`(0 = 不下发) |
| 全局配额 | `LLM_RPM`(0 = 不限)、`LLM_TPM`(0 = 不限)、`LLM_RATE_LIMIT_MAX_WAIT`(60 秒)；进程级双令牌桶，主 / 备端点共用，按真实 usage 结算 |
| 响应缓存 | `LLM_CACHE_ENABLED`(true)、`LLM_CACHE_TTL`(300 秒)、`LLM_CACHE_MAX_ENTRIES`(512)；并发相同 prompt 由 singleflight 合并，流式不缓存 |
| 内容级重试 | `LLM_CONTENT_RETRIES`(1)；JSON 不可解析 / 空文本 / 结构校验失败后的二次调用，0 关闭 |
| 熔断 | `LLM_CB_FAILURE_THRESHOLD`(5)、`LLM_CB_RECOVERY_TIMEOUT`(30 秒)、`LLM_CB_HALF_OPEN_MAX`(1)；打开后切备用端点或快速失败 |
| 结构化输出 | `LLM_STRUCTURED_PROMPT_HINT`(true)；关闭后本地校验仍生效 |
| Agent 对齐开关 | `AGENT_LLM_MAX_RETRIES`(0)、`AGENT_FALLBACK_ON_FIRST_ERROR`(false)；列入 `.env` / `.env.example`，默认全关。前者由 `GovernanceMiddleware` 内的 `CallPolicy.run` 执行，后者由中间件在首事件前判定补切，均不经过节点层 |
| Redis | `REDIS_HOST`(localhost)、`REDIS_PORT`(6379)、`REDIS_DB`(0)、`REDIS_PASSWORD`(空转 None)、`REDIS_MAX_CONNECTIONS`(10)、`REDIS_DEFAULT_EXPIRE`(1800) |
| MinIO | `MINIO_HOST`(localhost；部署态写死 IP)、`MINIO_PORT`(9000)、`MINIO_SECURE`(false)；默认桶名 `MINIO_BUCKET`(`xagent`) 是 `app/core/defaults.py` 的代码内常量，无对应环境变量、不占 71 键集合 |
| GBase | `GBASE_HOST`(localhost)、`GBASE_PORT`(5258)、`GBASE_DB`(opera) |
| 外部端点 | `RAG_SERVICE_URL`、`QUERY_KNOWLEDGE_BY_IDS_URL`、`ZC_USER_INFO_API_URL`、`API_CODE_EXTEND_URL`、`HISTORY_LOG_URL`、`KEYWORDS_URL`、`KNOWLEDGE_IDS_BY_KEYWORD_URL`、`DOC2MD_URL`、`INFO_QUERY_TIMEOUT`(300)、`DOC2MD_TIMEOUT`(360) |

外部端点组的代码内默认值（`app/core/defaults.py`）：`RAG_SERVICE_URL` / `QUERY_KNOWLEDGE_BY_IDS_URL` 为 `http://localhost:8001`，`ZC_USER_INFO_API_URL` 为 `http://localhost:8002`，`API_CODE_EXTEND_URL` / `HISTORY_LOG_URL` / `KEYWORDS_URL` / `KNOWLEDGE_IDS_BY_KEYWORD_URL` 为 `http://localhost:8005`，`DOC2MD_URL` 为 `http://localhost:23345/api/v1/convert`；这些是本地开发占位值，实际取值由部署环境提供（属外部依赖；获取渠道 / 责任人：待部署方填写）。缺失时使用上述默认值，不阻断启动。

上述上游地址与凭据属外部依赖，由部署环境提供，本文档不列取值（属外部依赖：获取渠道 / 责任人：待部署方填写；缺失行为：上表三组必填项由 `Settings.validate()` 检查、缺一即在启动阶段抛 `RuntimeError`，其余键使用 `app/core/settings.py` 内声明的代码默认值，不阻断启动）。外部端点默认值集中在 `app/core/defaults.py`；请求级运行约束（`ASK_TIMEOUT_SECONDS`=600、`MAX_CONCURRENT_REQUESTS`=32、`WORKFLOW_RECURSION_LIMIT`=40 等）为代码内固定值，不占 71 键集合。其余同组固定值（`app/core/defaults.py`）：`AGENT_RECURSION_LIMIT`=40、`GET_SIMILAR_QA_TIMEOUT_SECONDS`=120、`STARTUP_DEGRADED_TTL_SECONDS`=300、`STARTUP_REPROBE_TIMEOUT_SECONDS`=5。

能开 OpenAPI 与智策工号的键名：`ZHICE_STAFF_NO`、`NK_BALANCE_BASE_URL` / `NK_BALANCE_CLIENT_ID` / `NK_BALANCE_CLIENT_SECRET` / `NK_BAOYUEFEI_BASE_URL` / `NK_BAOYUEFEI_CLIENT_ID` / `NK_BAOYUEFEI_CLIENT_SECRET`（`app/core/settings.py` 的「外部固定上游」组，`.env.example` 第 72–77 行与第 61 行）。属外部依赖：获取渠道 / 责任人：待部署方填写，仓库不提供取值；缺失行为：除 `ZHICE_STAFF_NO` 默认 `00000000`（`app/core/defaults.py`）外均为空串默认值，不阻断启动，请求期该业务无法到达上游（推断：`InfoQueryService._safe_query` 把异常转成「查询失败: ...」/「执行异常: ...」文本回填 `ref_info`，见 `app/data_acquisition/party_interfaces/README.md`）。

## 架构与工作流

### 分层与装配

`AppContext` 是唯一装配点，在 `__post_init__` 一处构造全部服务，由 lifespan 创建与关闭，工作节点通过参数注入依赖。基础设施进程内唯一：共享 httpx 连接池、GBase 池（`pool_recycle=1800` 主动回收老化连接）、Redis / MinIO 客户端，全部在 `aclose()` 逆序释放。

### 大模型调用能力域

`app/infrastructure/llm/` 是唯一出口，业务层只调 `invoke_json` / `invoke_text` / `invoke_stream` 三个公共方法：传输层重试（仅连接失败 / 超时 / 429 / 5xx，SDK 重试显式关闭）、内容级重试、RPM/TPM 双令牌桶、响应缓存与 singleflight、熔断与备用端点、结构化输出本地校验、token 计量。成功调用记录一次「模型 / 端点 / 请求ID / 尝试次数 / 耗时 / token 用量」，异常时写完整错误上下文（不含 api_key）。

`CallGovernor`（`app/infrastructure/llm/governance.py`）是配额预扣/结算、熔断记账与成功失败日志口径的**唯一状态机**，`CallPolicy` 是重试/退避/异常分类的唯一执行器。两条链路只在各自时机调用 `begin` / `succeed` / `fail`：

- `LLMService._call_with_retry` / `invoke_stream` 在 `_invoke_raw` 层配对；
- `GovernanceMiddleware`（`app/agents/middleware_governance.py`）用 LangChain 1.x 的 `awrap_model_call` 一等拦截点配对，request / response 显式成对；主备切换经 `ModelRequest.override(model=...)` 在单次调用内完成，只编译一张 agent 图。

`CallGovernor.begin(..., prompts=parts)` 由两条链路登记票据，`/ready` 的 `agent_governance` / `llm_governance` 直接反映各端点真实在途调用（含 `prompts` 维度）。未成对票据的 TTL 判定与结算只在内核 `stale_keys` / `settle_stale`，运维入口为 `GET /ready?settle_stale=1`。治理层不构造也不改写任何 custom stream 事件，SSE 形状仍由 `core/stream_events.py`、`make_node` 与 `EventAdapter` 决定。

### 节点与链路

`NodeSpec` 声明式描述节点名、handler、事件文案、`emit` 白名单与 `on_error` 兜底；`__post_init__` 校验 `on_error ⊆ emit`，避免死配置。`make_node` 统一计时、事件发射与异常兜底，节点耗时记入 `node_durations` / `total_duration`，同名节点重复执行以 `#2/#3…` 计数。

两条取数链路按来源分模块：`vector_retrieval`（Milvus 中间件 / 向量检索，含 metadata 契约）与 `party_interfaces`（甲方接口 zc / nk / GBase，含参数提取），各自 README 说明契约与要素来源。

投机预取（如时间范围解析）由 `core/tasks.py` 用 contextvars 可变字典登记后台任务，HTTP 层在 `finally` 统一取消回收；句柄不进 `GraphState`，状态保持可序列化纯数据。

请求级截止时间由 `core/deadline.py` 用 contextvars 绑定（与 `core/tasks.py` 同一套传递策略）：HTTP 层拿到并发槽后一处 `bind_deadline`，LLM / 附件 / Agent 各层用 `capped()` 把自身超时压到剩余预算内，只读不取消；超时收尾仍由 `_event_stream`（发 `data: [DONE]`）与 `cancel_request_tasks()` 统一负责，不引入跨 yield 的取消、不改事件形状。

### 缓存、子图与治理票据

- 进程内 TTL+LRU 缓存与 singleflight 的唯一内核在 `app/infrastructure/ttl_cache.py`（`TTLCache` / `SingleFlight`）；`llm/cache.py` 的 `ResponseCache` 复用同一内核，只保留 `enabled` 开关、命中统计与成功写回。`get_or_fetch` / `get_or_run` 共用 `SingleFlight.run`，不再各写一份 Future 记账。**关键词召回链路刻意不启用 singleflight**：失败 / 空结果原因需由每个调用方各自 `_note` 到 `reasons`，合并并发会改变 `candidate_select` 过程日志条数。
- 前端 `formTable` 的 `answerType` 判定与接口码归一化集中在 `app/domain/display_policy.py`，图表数据构造仍是 `domain/zhice_params.chart_of` 唯一实现；主生成链路、Agent 工具与 `InfoQueryService._reshape_result` 共用一份策略。
- `ExecutorAgentRunner` 只编译一张 agent 图（`_agent`），并显式注入 `AGENT_RECURSION_LIMIT`；主备切换经 `ModelRequest.override` 在单次模型调用内完成。ANS 两条链路的备用端点共用独立 `CircuitBreaker`。
- `AppContext` 按端点构造唯一 `CallGovernor` 并注入所有 `LLMService` 与 `GovernanceMiddleware`（`ctx.governors`）：ANS 主端点的普通生成与 Agent 链路共用同一状态机，`_tickets`、连续脏输出计数与日志口径不再按链路分裂；`ctx.governance` 仍是 ANS 主端点那个实例。生产链路的 `begin` 都传 `key`，`/ready` 的 `llm_governance` 反映各端点真实在途调用；`_invoke_raw` 把结算放进 try 块，取消 / 异常均成对释放名额与额度。**TTL 自动结算刻意不启用**：超过 `ENTRY_TTL_SECONDS` 的长流式调用仍可能正常收尾，自动按失败结算会误记熔断失败并让真实 usage 无法结算；`AppContext.settle_stale_governors()` 是显式运维入口，经 `GET /ready?settle_stale=1` 触发；默认 `/ready` 只暴露 `stale` 计数，不在健康检查里做副作用清扫。

### 已知约束（长期运行需关注）

- **单实例硬约束**：`_REQUEST_SLOTS`、限流 / 缓存 / 熔断 / 治理状态机 / 降级快照 / 连接池均为进程内对象。编排副本数固定 1、不加 `--workers`（`deploy/README.md`）；要水平扩展须先把这些状态外置，否则额度按实例数翻倍、熔断状态与 `/ready` 结论分裂。
- **请求级 deadline 全链路覆盖**：`app/core/deadline.py` 由 HTTP 层一处绑定端到端预算，`CallPolicy.run` 的整体超时、`invoke_stream` 的单 chunk 读、附件单文件 / 整批转换与 `/getSimilarQA` 的 `wait_for` 用 `capped()` 收敛；RAG / ZC / 能开 / 关键词 / 文档转换等取数客户端统一由 `app/infrastructure/http.py` 的 `TimeoutPolicy.timeout()` 在构造 httpx 超时时对 read/write 做同一份 `capped()`，不再各写一套预算。未绑定预算（单测 / 独立调用）时各层超时数值原样生效；`/ask` 到点仍只发 `[DONE]`，`/getSimilarQA` 返回已收集结果（非流式接口无心跳）。
- 容器 HEALTHCHECK 固定探 `/health`；readinessProbe 必须指向 `/ready`，示例与该探针的局限（不探 RAG / MinIO / doc2md）见 `deploy/README.md`。
- 时间口径是 naive `datetime.now()`，全应用唯一的当前时间入口在 `app/core/clock.py`，依赖容器本地时区（`Dockerfile` 固定 `TZ=Asia/Shanghai`），与上游 `YYYY-MM-DD HH:mm:ss` 字符串一致。

## 验证

```bash
python scripts/check_lock.py   # 锁文件一致性
python -m pytest -q            # 34 个纯逻辑单测文件，不连外部服务（需先安装项目依赖）
```

`./run.sh build` 的构建前置跑第一步。

两条命令均以退出码 0 为通过：`python scripts/check_lock.py` 通过时打印「锁文件校验通过：…」，不一致时打印「锁文件校验失败：」并返回 1；`python -m pytest -q` 需无 failed / error。

`tests/manual/` 由 `pyproject.toml` 的 `norecursedirs` 排除，不会被误收集去连真实服务；其中 `llm_connectivity.py` 与 `sql_api_connectivity.py` 直接调用 `os.getenv`，按 `tests/.env` 而非仓库根 `.env` 读取。`tests/.env` 属外部依赖：获取渠道 / 责任人：待部署方填写；缺失行为：`load_dotenv(dotenv_path=env_path)` 不报错，两个脚本的 `os.getenv` 读不到值，`sql_api_connectivity.py` 打印「错误：未在 .env 中找到 ZC_USER_INFO_API_URL」后返回，`llm_connectivity.py` 的 `AsyncOpenAI` 拿到空 `api_key` / `base_url`。
