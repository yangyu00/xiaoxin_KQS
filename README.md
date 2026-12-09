# 小信知识问答系统

基于 **FastAPI + LangGraph** 的智能客服问答服务，采用分层架构组织工作流编排与业务服务。

## 项目概述

本仓库是一个「检索 + 匹配 + 业务数据查询 + 流式生成」的客服问答后端：接收自然语言问题（可带附件、历史会话 ID、区域编号），经 LangGraph 状态机编排后，返回供前台客服人员直接使用的回复（`app/services/answer_generation.py` 的系统提示词明确要求「供前台客服人员直接使用」）。仓库不含前端页面、向量检索服务本体、LLM 服务与业务数据库，这些均为通过 `*_URL` 与凭据键指向的外部上游。

一次请求的端到端链路：`app/api/routes.py` 把请求体转成 `initial_state()` 构造的 `GraphState`（34 个键，`total=False`，见 `app/domain/state.py`）；`app/workflow/graph.py` 在 `lifespan` 中把 14 个 `NodeSpec`、9 条条件边与 5 条静态边编译成 `CompiledStateGraph`，入口节点为 `skip_connection`；每个节点由 `app/workflow/handlers.py` 描述「算什么」，由 `make_node` 统一处理计时、`logs` / `messages` 事件与异常兜底；业务算法落在 `app/services/`，两类取数实现按来源落在 `app/data_acquisition/`（向量检索 / 甲方接口），其余外部连接落在 `app/infrastructure/`。`/ask` 以 `text/event-stream` 逐节点推送事件并以 `data: [DONE]` 结束，`/getSimilarQA` 从 `get_similar_qa` 事件取回结果后返回 `SearchResponseData` JSON，`/health` 只返回健康状态。

核心能力：历史会话状态恢复、附件内容抽取与报错附件改写、问题清洗与要素抽取（错误信息 / 资源序号 / 产品名称 / 产品 ID / 号码）、RAG 检索与规则过滤、LLM 候选筛选与 QA 匹配、按匹配条目 `metadata` 触发用户信息查询或多接口、跳转、LLM 流式答案生成与附件展示判断。每个节点的耗时记入 `node_durations` / `total_duration`，同名节点重复执行以 `#2/#3…` 计数，无次数上限。

大模型调用统一收敛在 `app/infrastructure/llm/`：传输层重试与超时、内容级重试、全局 RPM/TPM 配额、响应缓存与并发幂等、熔断与备用端点、结构化输出校验、token 计量；所有 loguru 日志与节点事件通过 `contextvars` 串联同一个 `request_id`，并由 `X-Request-ID` 响应头回写。

运行形态：单进程 FastAPI 应用（`uvicorn app.main:app`），以 Docker 容器常驻（随包 `Dockerfile`，单阶段构建）；Python >= 3.11；应用主体的环境变量只在 `app/core/settings.py` 读取，`tests/manual/` 下 2 个连通性脚本例外，直接调用 `os.getenv`；随包 `.env` 与 `.env.example` 共 62 个键（含 SELF_HOST）；`Settings.validate()` 只校验 INT/ANS LLM、MinIO、GBase 三组必填项，其余键使用代码内默认值。外部上游的键组与缺失行为见「配置约定」的外部依赖清单。

时间口径依赖容器本地时区：`app/data_acquisition/party_interfaces/parameters.py` 的 `parse_time_range` / `compute_cycle` 与 `app/services/answer_generation.py` 使用无时区信息的 `datetime.now()`；`Dockerfile` 固定 `TZ=Asia/Shanghai`，`settings.py` 未提供 `TZ` 应用配置项，部署时需确认该时区与业务口径一致。


## 目录结构

```
xiaoxin_kqs/
├── app/
│   ├── main.py                  # create_app() 工厂：只组装
│   ├── api/                     # HTTP 契约：schemas.py / routes.py
│   ├── core/                    # settings / context / logging / tracing / messages
│   ├── data_acquisition/        # 数据获取层：两类取数按来源分模块（见其 README）
│   │   ├── vector_retrieval/    #   A：Milvus 中间件 / 向量检索，含 metadata 契约
│   │   └── party_interfaces/    #   B：甲方接口 zc / nk / GBase，含参数提取
│   ├── domain/                  # GraphState（状态定义）
│   ├── workflow/                # graph / routing / nodes / handlers / tracking
│   ├── services/                # 业务算法：匹配 / 候选 / 生成 / 流式输出
│   ├── infrastructure/         # Redis / MinIO / HTTP / 文件与号码工具 / LLM 客户端
│   │   └── llm/                #   调用能力域：配额 / 缓存 / 熔断 / 结构化校验 / 重试
│   └── resources/               # 通用知识等静态数据
├── tests/                       # 纯逻辑单元测试（无需外部服务）
│   └── manual/                  # 需外部服务的手动连通性 / 冒烟脚本
├── pyproject.toml
├── Dockerfile                   # 单阶段容器构建（不含 compose 编排）
├── .env                         # 随包交付的配置，共 62 个键（含 SELF_HOST）
└── .env.example                 # 字段模板，用于换环境时对照
```

`tests/manual/` 由 pytest 的 `norecursedirs` 排除，不会被误收集去连真实服务。

## 快速开始

运行环境：Python >= 3.11（`pyproject.toml` 的 `requires-python`），依赖由
`pip install -e ".[dev]"` 安装。

```bash
pip install -e ".[dev]"
uvicorn app.main:app --host 0.0.0.0 --port 23333
```

`.env` 已随包提供。本机地址不再写死 IP，换服务器（例如 `134.84.27.37` →
`134.84.27.39`）无需改动任何配置，详见「换服务器配置：SELF_HOST」。
外部固定地址（LLM / GBase / ZC 等）与凭据仍按 `.env.example` 对照填写。

> 服务依赖外部 LLM、Redis、GBase、MinIO 与 RAG 服务。启动时会校验必填配置，
> 缺失会以明确的错误信息阻断，而不是在运行中途抛出 `KeyError`。

### 启动前置与顺序

服务为单进程 FastAPI 应用，由 `uvicorn app.main:app` 启动。`lifespan` 内依次执行
`Settings.validate()` 与 `AppContext.startup()`：前者校验必填配置，后者建立 GBase
连接池并按 `WARMUP_ON_STARTUP` 调用两个 LLM 客户端各一次。启动期仅访问 GBase（`GBASE_HOST` / `GBASE_PORT`）与两个 LLM 端点（`INT_LLM_BASE_URL` / `ANS_LLM_BASE_URL`）；
Redis（`REDIS_HOST` / `REDIS_PORT`）、MinIO、`RAG_SERVICE_URL` 等其余外部端点在请求期按需访问，
`AppContext.startup()` 不探测其可达性。配置缺项时 `validate()` 以 `RuntimeError` 阻断启动；
GBase 建连或 LLM 预热失败会抛出异常，同样使启动失败。启动成功的判定信号：`GET /health` 返回
`{"status":"healthy","service":"knowledge-qa-system"}`。
- 常驻方式：采用 Docker 容器常驻。仓库提供 `Dockerfile`（单阶段构建）与 `uvicorn app.main:app` 的前台单进程启动命令；不含 compose 编排文件，多容器编排由部署方自行补充，构建与运行命令见下节。
- 启动期与请求期的上游边界：`AppContext.startup()` 内只建立 GBase 连接池，并按 `WARMUP_ON_STARTUP` 调用两个 LLM 客户端各一次；`redis_client` 为 `app/infrastructure/redis_client.py` 的模块级共享实例，`RAG_SERVICE_URL` 等其余外部端点不在 `startup()` 内访问。

### Docker 常驻

随包 `Dockerfile` 为单阶段构建（基础镜像 `python:3.11-slim`，依据 `pyproject.toml` 的
`requires-python >= 3.11`），仅把 `pyproject.toml`、`README.md` 与 `app/` 打进镜像，
**不复制 `.env`**。

```bash
docker build -t xiaoxin-kqs:v2 .
docker run -dit --name xiaoxin_kqs -p 23333:23333 \
  --user "$(id -u):$(id -g)" \
  --security-opt seccomp=unconfined \
  -v "$(pwd):/app" \
  -e "SELF_HOST=$(hostname -I | cut -d' ' -f1)" \
  --restart unless-stopped \
  xiaoxin-kqs:v2
```

一键运行用 `./run.sh`（镜像需提前手动 `docker load -i <归档>.tar` 导入；脚本启动时不再查找 / 导入 tar 包，直接用已有镜像启动）或 `./run.sh build`
（自行构建并启动），详见 `how_to_run` 与 `DOCKER.md`。三条固定约束：
容器内进程 uid/gid 与执行脚本的用户一致、`--security-opt seccomp=unconfined`、
整个项目目录直接挂载到 `/app`（可写，不再单独挂 `.env`）。

配置注入口径：`app/core/settings.py` 以 `load_dotenv(BASE_DIR / ".env", override=False)`
读取 `/app/.env`（随整个项目挂载进入容器），已注入的环境变量优先，因此也可用
`docker run --env-file .env`；但随包 `.env` 有 1 个带引号的值，`--env-file` 会把引号
按字面带入，故推荐挂载方式。`run.sh` 启动前会以运行者身份 `mkdir -p logs`，
供 loguru 写 `/app/logs/app.log`。
本机地址口径见「换服务器配置：SELF_HOST」：`.env` 内本机上游统一写 `${SELF_HOST}`，
`./run.sh` 自动注入部署机 IP；手动 `docker run` 需照上面的命令自行加 `-e SELF_HOST=<部署机IP>`。
容器暴露 `23333`（`API_PORT` 默认值），内置 `HEALTHCHECK` 轮询 `GET /health`；
启动成功信号同为 `GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`。

仓库不含 `docker-compose.yml` 或任何编排文件；Redis、GBase、MinIO、RAG 与各 `*_URL`
上游仍由部署方在容器外提供，多容器编排需自行补充。

## 换服务器配置：SELF_HOST

### 为什么需要它

原 `.env` 里 `134.84.27.37` 一共出现 **10 次**：`REDIS_HOST`、`MINIO_HOST`、
`RAG_SERVICE_URL`、`QUERY_KNOWLEDGE_BY_IDS_URL`、`MULTIAPI_SERVICE_URL`、
`API_CODE_EXTEND_URL`、`HISTORY_LOG_URL`、`KEYWORDS_URL`、
`KNOWLEDGE_IDS_BY_KEYWORD_URL`、`DOC2MD_URL`。它们指向的都是 Redis / MinIO / RAG /
multi_api / xxa / doc2md 所在**部署机（宿主机）的 IP**。应用跑在 Docker bridge 容器里，
容器内 `localhost` 指向容器自身，连不到宿主机服务，所以不能直接换成 `127.0.0.1`；
按原写法每换一台服务器就要把这 10 行全改一遍。

其余 IP（`134.84.255.13` 大模型、`134.85.16.139` GBase、`134.80.191.196` ZC 规则）
是**外部固定上游**，不属于本机地址，不随部署机变化。

### 做法

1. `.env` 顶部新增唯一开关 `SELF_HOST=`，10 处硬编码全部改成 `${SELF_HOST}`，
   配置文件里不再出现本机 IP。
2. `run.sh` 启动时自动探测部署机 IP 并以 `-e SELF_HOST=<ip>` 注入容器。探测顺序：
   显式 `SELF_HOST=<IP>` > `.env` 里填的值 > `ip -4 route get 1.1.1.1` 的 src >
   `hostname -I` 第一个地址；全部失败则报错退出。
3. `load_dotenv(..., override=False)` 保证注入值优先，`python-dotenv>=1.0` 展开 `.env`
   中的 `${SELF_HOST}`；`app/core/settings.py` 的 `_str()` 再做一次占位符解析，兼容
   `--env-file` / `os.environ` 直接注入字面量的场景（写死 IP 的旧配置原样工作）。
4. `Settings.validate()` 在启动期检查本机地址：残留 `${`、为空或变成 `http://:port/...`
   即报错并提示注入 `SELF_HOST`，不会带病运行到请求期。

### 换服务器怎么用

| 场景 | 操作 |
| --- | --- |
| 常规（推荐） | 直接 `./run.sh`，自动探测新机器 IP，配置一行都不用改 |
| 多网卡 / 探测不准 | `SELF_HOST=134.84.27.39 ./run.sh` |
| 手动 `docker run` | 加 `-e SELF_HOST=134.84.27.39`（或用上节命令的自动探测写法） |
| 不用 Docker、本地 uvicorn | `export SELF_HOST=134.84.27.39` 后启动，或给 `.env` 的 `SELF_HOST` 填值 |
| 只想改一行 | 把 `.env` 里 `SELF_HOST=` 填成实际 IP |

优先级：**`-e` / `export` > `.env` 中填值 > `run.sh` 自动探测**。

### 注意事项

- 上游服务需监听 `0.0.0.0`（或部署机 IP）；若只绑定了旧网卡地址，换机器后服务本身仍要调整。
- `docker run --env-file .env` 会把 `${SELF_HOST}` 当字面量注入，此时配置层的第二层解析兜底，
  但仍需同时提供 `SELF_HOST`；推荐按上文挂载 `.env` 的方式。
- 更彻底的思路是容器改用 `--network=host`、本机地址全写 `localhost`，连 `SELF_HOST` 都不需要；
  代价是与宿主机共享网络、端口冲突、`-p` 映射失效，且 Docker Desktop 不支持 host 网络。
  本次未采用，保持原有部署约束不变。
- `.env` 内含原有明文凭据，压缩包请按原仓库口径保管，覆盖配置文件前建议备份。

### 实现落点与验证

改动落在 `.env`、`.env.example`、`app/core/settings.py`、`run.sh`、
`tests/test_settings.py` 与 `README.md` / `DOCKER.md` / `how_to_run`；配置键数 61 → 62。

已验证：注入 `SELF_HOST=134.84.27.39` 后 10 个地址全部解析为 `.39` 且
`Settings.validate() == []`；不注入时启动期明确报错，不产生 `http://:port/...`；
`pytest tests/test_settings.py -q` 11 passed（原有 8 + 新增 3），`bash -n run.sh` 通过。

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
  `redirection`、`formTable`，流以 `data: [DONE]` 结束。
- `/ask` 事件形状：`messages` 含 `type` / `current_node` / `node_state` / `output` / `request_id`；`logs` 含 `type` / `current_node` / `node_duration` / `total_duration` / `request_id` 及 `NodeSpec.emit` 声明的状态字段（由 `app/workflow/tracking.py` 的 `make_node` 发射）；`app/services/multi_api.py` 另把上游 `tool_monitor` / `redirection` 数据转成 `logs` 事件（含 `type` / `current_node` / `content`）发射；`answer_chunk` 含 `type` / `current_node` / `content` / `request_id`；`formTable` 含 `type` / `answerType` / `content`，由 `answer_generation` 在 `api_code` 命中 `YESY_ZJYEBD` 或 `baoyuefei` 时发射。
- 事件发射口径：`make_node` 恒定通过 `get_stream_writer()` 把 `messages` / `logs` 事件写入 LangGraph custom stream，不区分运行模式；`/ask` 与 `/getSimilarQA` 均固定以 `stream_mode="custom"` 消费。节点异常仍由 `logger` 记录业务日志。`messages` / `logs` / `answer_chunk` 事件均带 `request_id`，与响应头 `X-Request-ID`、所有 loguru 日志（patcher 自动注入）使用同一个值。
- LLM 调用口径：客户端独立在 `app/infrastructure/llm/`（`LLMService`），业务层只调 `invoke_json` / `invoke_text` / `invoke_stream` 三个公共方法。正常返回不向 custom stream 推送「大模型输入 / 输出」调试信息；成功调用记录一次「模型 / 端点 / 请求ID / 尝试次数 / 耗时 / token 用量」日志，调用异常、JSON 不可解析、结构校验失败、文本响应为空或流式生成中断时，把 `system_prompt`、`user_input`、原始返回、已生成内容、模型与端点、异常堆栈写入错误日志（不记录 api_key）。
  - **传输层**：按 `LLM_MAX_RETRIES` 指数退避 + 抖动重试，仅对连接失败 / 超时 / 429 / 5xx 生效，4xx 与未分类异常不重试；SDK 自带重试显式关闭，避免叠加放大。整体超时与流式单 chunk 读超时均可配置。
  - **内容层**：`LLM_CONTENT_RETRIES` 控制 JSON 不可解析 / 空文本 / 结构校验失败后的二次调用，把失败原因回注到 user_input；耗尽后仍走原有兜底（`fallback` / 空串）。
  - **配额与复用**：`LLM_RPM` / `LLM_TPM` 是进程级共享的双令牌桶，按真实 usage 结算；`LLM_CACHE_*` 控制响应缓存（LRU + TTL），并发的相同 prompt 由 singleflight 合并为一次上游请求；流式不缓存。
  - **熔断与备用**：`LLM_CB_*` 控制连续失败阈值 / 恢复时间 / 半开试探数，熔断打开时切 `*_FALLBACK_*` 备用端点（三项齐全才启用），无备用则快速失败。
  - **结构化输出**：`invoke_json` 可传 `response_model`（pydantic）或 `schema`（JSON Schema），本地严格校验并把 Schema 作为提示注入；已接入 `qa_matching._select_best_match_from_candidates` 与 `candidate_selection.select_candidates`，其余调用点可渐进接入。
  - 流式仅在首包前失败时重试；已推送内容后的断流直接抛错，避免前端收到重复答案。失败兜底不变：异常最终上抛由 `make_node` 统一兜底。
- `POST /getSimilarQA` 请求体为 `SearchRequest`（`query` 必填、`region_num` 可选），
  响应模型 `SearchResponseData`：`query` / `results` / `total` / `search_time_ms`。
- `GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`。

`/ask` 的对外字段为 `userId`（`Field(alias="userId")`），内部字段为 `user_id`；
`QuestionRequest.model_config` 启用 `populate_by_name=True`。

## 配置约定

- 应用主体的环境变量只在 `app/core/settings.py` 读取，业务代码不调用 `os.getenv`；`tests/manual/llm_connectivity.py` 与 `sql_api_connectivity.py` 例外，直接调用 `os.getenv`。
- `.idea/` 随包存在（9 个文件）；`.env.example` 是换环境时的字段模板。


必填配置与缺失行为（`Settings.validate()` 逐项检查，缺一即在启动阶段抛
`RuntimeError`）：

| 键组 | 检查内容 | 缺失行为 |
| --- | --- | --- |
| `INT_LLM_*` / `ANS_LLM_*` | `BASE_URL` / `API_KEY` / `MODEL_NAME` 三者非空 | 阻断启动 |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | 两者非空 | 阻断启动 |
| `GBASE_USER` / `GBASE_PASSWORD` | 两者非空 | 阻断启动 |

其余键在 `Settings` 中均带默认值，缺失不阻断启动（`validate()` 仅检查上表三组）。


非必填键的键名与代码内默认值（`app/core/settings.py`；缺失时使用该值）：

| 键组 | 键名（默认值） | 缺失行为 |
| --- | --- | --- |
| 服务运行 | `API_HOST`(0.0.0.0)、`API_PORT`(23333)、`WARMUP_ON_STARTUP`(true) | 使用代码内默认值，不阻断启动 |
| 意图 / 答案 LLM | `INT_LLM_TEMPERATURE`(0.1)、`ANS_LLM_TEMPERATURE`(0.1)；两组 `BASE_URL` / `API_KEY` / `MODEL_NAME` 默认空串 | 两组 `BASE_URL` / `API_KEY` / `MODEL_NAME` 由 `validate()` 检查，缺一即阻断启动；温度项使用默认值 |
| 大模型调用策略（传输层） | `LLM_TIMEOUT`(60)、`LLM_STREAM_READ_TIMEOUT`(60)、`LLM_MAX_RETRIES`(2)、`LLM_RETRY_BACKOFF_BASE`(0.5)、`LLM_RETRY_BACKOFF_MAX`(8)、`LLM_RETRY_JITTER`(0.25)、`LLM_MAX_TOKENS`(0 = 不下发) | 使用代码内默认值，不阻断启动；INT / ANS 两类模型共用一份 `LLM_CALL` 策略 |
| 全局配额 | `LLM_RPM`(0 = 不限)、`LLM_TPM`(0 = 不限) | 进程级共享令牌桶；主 / 备用端点共用，按真实 usage 结算 |
| 响应缓存 | `LLM_CACHE_ENABLED`(true)、`LLM_CACHE_TTL`(300 秒)、`LLM_CACHE_MAX_ENTRIES`(512) | 非流式调用复用结果；并发相同 prompt 始终做 singleflight 去重；流式不缓存 |
| 内容级重试 | `LLM_CONTENT_RETRIES`(1) | JSON 不可解析 / 空文本 / 结构校验失败后的二次调用次数，0 关闭 |
| 熔断 | `LLM_CB_FAILURE_THRESHOLD`(5)、`LLM_CB_RECOVERY_TIMEOUT`(30 秒)、`LLM_CB_HALF_OPEN_MAX`(1) | 统计整次逻辑调用的成败；打开后切备用端点或快速失败 |
| 备用端点（可选） | `INT_LLM_FALLBACK_BASE_URL` / `_API_KEY` / `_MODEL_NAME`、`ANS_LLM_FALLBACK_BASE_URL` / `_API_KEY` / `_MODEL_NAME`（默认空串） | 三项齐全才启用熔断切换；配置不全只打 warning，不阻断启动 |
| 结构化输出 | `LLM_STRUCTURED_PROMPT_HINT`(true) | 是否把 JSON Schema 作为输出约束注入 system prompt；关闭后本地校验仍生效 |
| Redis | `REDIS_HOST`(localhost)、`REDIS_PORT`(6379)、`REDIS_DB`(0)、`REDIS_PASSWORD`(空串转 `None`)、`REDIS_MAX_CONNECTIONS`(10)、`REDIS_DEFAULT_EXPIRE`(1800) | 使用代码内默认值，不阻断启动 |
| MinIO | `MINIO_HOST`(localhost)、`MINIO_PORT`(9000)、`MINIO_SECURE`(false)；`MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` 默认空串 | 密钥两项由 `validate()` 检查，缺失阻断启动；其余使用默认值 |
| GBase | `GBASE_HOST`(localhost)、`GBASE_PORT`(5258)、`GBASE_DB`(opera)；`GBASE_USER` / `GBASE_PASSWORD` 默认空串 | 用户 / 密码两项由 `validate()` 检查，缺失阻断启动；其余使用默认值 |
| 外部端点 | `RAG_SERVICE_URL`、`QUERY_KNOWLEDGE_BY_IDS_URL`、`ZC_USER_INFO_API_URL`、`MULTIAPI_SERVICE_URL`、`API_CODE_EXTEND_URL`、`HISTORY_LOG_URL`、`KEYWORDS_URL`、`KNOWLEDGE_IDS_BY_KEYWORD_URL`（默认 `http://localhost:8001` ~ `http://localhost:8005`，逐键见 `app/core/settings.py`）、`INFO_QUERY_TIMEOUT`(300)、`DOC2MD_URL`(http://localhost:23345/api/v1/convert)、`DOC2MD_TIMEOUT`(360) | 使用代码内默认值，不阻断启动；实际上游地址由部署环境提供 |
上述上游地址与凭据属外部依赖，由部署环境提供；本文档不列取值。
全部配置项共 62 个键（含 `SELF_HOST`），键名与本地占位值见 `.env.example`（其键集合与随包 `.env` 一致）；`SELF_HOST` 由 `run.sh` 注入部署机 IP，`.env` 中 10 处本机地址以 `${SELF_HOST}` 引用它。`Settings` 对未提供的键使用 `app/core/settings.py` 内声明的默认值，`validate()` 除上表三组外，还会检查本机地址占位符是否已解析。

**GraphState 键清单（34 个，`app/domain/state.py`）**：`initial_state()` 构造的初始状态为
`history_id=None`、`file_id_list=None`、`user_id=None`、`create_time=None`、`session_id=None`、
`cached_phone=""`、`region_num=None`、`include_999=True`、`just_get_similar_qa=False`、
`access_key=""`、`current_node=""`、`original_question=<question>`、`additional_info=<attachment>`、
`cleaned_question=""`、`minimal_question=""`、`extracted_info={}`、`retrieved_qa=[]`、
`candidate_qa=[]`、`matched_qa=[]`、`last_matched_qa=[]`、`needs_redirection=False`、
`redirection_uri=None`、`needs_info_query=False`、`zc_query_parameter={}`、
`nk_query_parameter={}`、`after_info_query=False`、`is_multi_api=False`、`time_info_handle=None`、`final_answer=None`、
`attachment_exists=False`、`show_attachment=False`、`error=None`、`node_durations={}`、
`total_duration=0.0`；键的类型声明见 `app/domain/state.py`，`TypedDict(total=False)`。

`time_info_handle` 是 `preprocess_query` 启动的「时间解析 LLM」预取任务句柄，与
`rag_query` / `candidate_select` / `qa_match` 重叠执行，由 `info_query` 收割；历史快捷路径
不经过 `preprocess_query` 时该值为 `None`，`info_query` 回退本地解析。该字段仅进程内传递，
不进入 `emit` 白名单、不写 SSE 日志。


外部依赖取值清单（属外部依赖；只列键名与缺失行为，不列取值）：

| 外部依赖键组 | 缺失行为 | 获取渠道 / 责任人（占位） |
| --- | --- | --- |
| `INT_LLM_*` / `ANS_LLM_*` 的 `BASE_URL` / `API_KEY` / `MODEL_NAME` | `Settings.validate()` 报缺项，`lifespan` 抛 `RuntimeError` 阻断启动 | （待部署方填写；仓库不提供取值） |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`、`GBASE_USER` / `GBASE_PASSWORD` | 同上，阻断启动 | （待部署方填写；仓库不提供取值） |
| `GBASE_HOST` / `GBASE_PORT`、`REDIS_HOST` / `REDIS_PORT`、`RAG_SERVICE_URL` 及 `settings.py` 中其余 `*_URL` 端点 | `Settings` 使用代码内默认值，不阻断启动 | （待部署方填写；仓库不提供取值） |

上表取值与凭据属外部依赖，由部署环境提供；获取渠道与责任人由部署方填写，本仓库不列取值、不提供凭据。`INT_LLM_FALLBACK_*` / `ANS_LLM_FALLBACK_*` 同属外部依赖但为可选项，留空即不启用熔断切换，不影响启动。

补充：`tests/manual/llm_connectivity.py` 与 `sql_api_connectivity.py` 不读仓库根 `.env`，两脚本按 `Path(__file__).resolve().parent.parent / ".env"`（即 `tests/.env`）加载；所读 `INT_LLM_*` / `ZC_USER_INFO_API_URL` 的键名与缺失行为见上表，属外部依赖；本仓库不列取值、不提供凭据。`tests/.env` 由部署方提供，键名同主 `.env` 对应项；获取渠道 / 责任人：待部署方填写（仓库不提供取值）；缺失时两脚本读不到端点地址与凭据，连通性检查不通过（推断，属外部依赖）。


## 架构与工作流

### 分层与依赖

| 层 | 目录 | 职责 | 允许依赖 |
| --- | --- | --- | --- |
| 接入层 | `app/api` | 参数校验、状态构造、SSE 响应 | workflow / domain |
| 编排层 | `app/workflow` | 图装配、分支决策、节点横切逻辑 | services / core / domain |
| 业务层 | `app/services` | 检索、匹配、查询、生成等具体算法 | infrastructure / core / domain |
| 数据获取层 | `app/data_acquisition` | 两类取数实现：向量检索（metadata） / 甲方接口（zc / nk / GBase） | core / domain / infrastructure |
| 基础设施层 | `app/infrastructure` | Redis、MinIO、HTTP、文件与号码工具、`llm/` 大模型客户端 | core |
| 领域层 | `app/domain` | `GraphState`（状态定义）；检索协议模型归 `vector_retrieval/models.py` | 无 |
| 核心层 | `app/core` | 配置、依赖容器、日志、全链路 `request_id`、统一话术 | 无 |

分层依赖方向：`api → workflow → services / data_acquisition → infrastructure / domain → core`，
下层不反向依赖上层。`AppContext` 是唯一的装配点：14 个业务服务、两类取数客户端、
两个 LLM 主客户端（各可带一个备用客户端）、共享的 `LLMRateLimiter` / `ResponseCache`、HTTP 客户端与 GBase 连接池在 `AppContext.__post_init__` 中集中构造，由 FastAPI `lifespan`
创建并挂到 `app.state`，关闭时统一释放；Redis 使用 `app/infrastructure/redis_client.py` 的模块级共享实例，仅挂载到 `self.redis`。节点依赖由 `make_node(spec, ctx)`
闭包注入，事件恒定写入 custom stream。`AppContext` 作为唯一装配根是例外：它从 `core` 反向引用各层实现（含 `infrastructure/llm`）来构造依赖，但自身不参与业务逻辑，运行时依赖方向仍是单向的。共享额度与缓存意味着切备用端点不会让配额翻倍，也不会重复缓存同一份结果。

### 大模型调用能力域

`app/infrastructure/llm/` 是外部 LLM 的唯一出口，与 `redis_client.py` / `minio_client.py` 同级；它不含任何业务算法。

| 文件 | 职责 |
| --- | --- |
| `client.py` | `LLMService`：`invoke_json` / `invoke_text` / `invoke_stream` 三个公共方法，串联限流、缓存、熔断、两层重试、失败上下文日志与 token 计量 |
| `config.py` | `LLMCallConfig`：超时、两层重试、配额、缓存、熔断、生成约束与结构化开关 |
| `errors.py` | 可重试异常分类（连接 / 超时 / 429 / 5xx 重试，4xx 与未分类异常不重试）与领域异常 |
| `ratelimit.py` | `LLMRateLimiter`：RPM / TPM 双令牌桶，预扣 + 按真实 usage 结算 + 失败退还 |
| `cache.py` | `ResponseCache`：LRU + TTL 缓存与 singleflight 并发幂等去重 |
| `circuit_breaker.py` | `CircuitBreaker`：连续失败熔断、冷却后半开试探；由 `client.py` 决定是否切备用端点 |
| `structured.py` | pydantic / JSON Schema 本地校验、Schema 提示注入、缓存签名 |

SDK 自带重试由 `max_retries=0` 显式关闭，避免与本模块重试叠加上游压力；`max_retries` 只计首次失败后的传输层重试，`content_retries` 独立计内容级重试，退避为指数增长叠加随机抖动。`timeout` 作为整体请求超时下发给端点，`LLM_STREAM_READ_TIMEOUT` 约束流式单个 chunk 的等待上限。INT / ANS 两个模型各装配一个 `LLMService` 实例，共用一份 `Settings.LLM_CALL` 策略与同一份共享 limiter / cache；启动预热也走 `invoke_text`，同样受策略与调用日志覆盖。流式失败日志中的「已生成内容」由客户端统一记录，`answer_generation` 的流式生成与失败上下文日志由客户端处理。`candidate_selection` 的局部 `Semaphore(8)` 作为单请求并发上限，与全局 RPM / TPM 配额形成两层防护。

### 全链路请求标识

接入层中间件 `app/core/logging.py:log_requests` 为每个 HTTP 请求绑定 `request_id`（优先取上游 `X-Request-ID`，做白名单校验防日志注入），并回写同名响应头；`app/core/tracing.py` 用 `contextvars` 保证跨 async task / LangGraph 节点自动传递。`configure_logging()` 通过 loguru patcher 给每条日志注入 `{extra[request_id]}`；`make_node` 的 `messages` / `logs` 事件与 `answer_generation` 的 `answer_chunk` 事件也带同一 ID。业务函数无需显式传参，排查一次问答时可用响应头或任一条日志的 ID 串起全链路。

### 数据获取分层（两类取数模块）

项目的数据获取按来源拆成两个独立模块，均位于 `app/data_acquisition/`：

| 模块 | 来源 | 关键实现 | 模块级 README |
| --- | --- | --- | --- |
| `vector_retrieval/` | 部署的中间件进程查 Milvus，返回相似 QA 与 `metadata` | `RAGService`、`RetrievedAddService`、`metadata.py`、`keywords_client.py`、`models.py` | [metadata 字段清单与作用](app/data_acquisition/vector_retrieval/README.md) |
| `party_interfaces/` | 甲方查询接口：智策中枢 zc、能开 nk、GBase | `InfoQueryService`（编排）、`ZCClient`、`NKClient`、`QueryParameterBuilder`、`nengkai/`、`gbase.py` | [zc 参数与提取方式、nk 各业务入参](app/data_acquisition/party_interfaces/README.md) |

- zc 采用「全量提取参数、一次性下发、接收方自动过滤」；nk 每个业务维护专属入参和处理逻辑。
- B 侧不直接读 metadata 原文，只通过 A 侧的 `metadata.extract_full_code` 拿接口编码。
- 边界、模块归属与新增接口 / 字段的约定见 [app/data_acquisition/README.md](app/data_acquisition/README.md)。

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
共用同一个 `after_matched` 决策函数。实际的分支口径（9 条条件边、5 条静态边）：

| 源节点 | 决策函数 | 目标节点 |
| --- | --- | --- |
| `skip_connection` | `after_skip_connection` | `is_spec_answer` / `stuff_matched_qa` / `answer_generation` |
| `stuff_matched_qa` | `after_matched` | `redirection` / `info_query` / `multi_api` / `answer_generation` |
| `is_spec_answer` | `after_is_spec_answer` | `attachment_data_extract` / `answer_generation` |
| `attachment_data_extract` | `after_attachment_data_extract` | `preprocess_query` / `answer_generation` |
| `rag_query` | `after_rag_query` | `candidate_select` / `answer_generation` |
| `candidate_select` | `after_candidate_select` | `qa_match` / `answer_generation` / `get_similar_qa` |
| `qa_match` | `after_matched` | `redirection` / `info_query` / `multi_api` / `answer_generation` |
| `info_query` | `after_info_query` | `multi_api` / `answer_generation` |
| `multi_api` | `after_multi_api` | `redirection` / `END` |

静态边：`preprocess_query → rag_query`、`answer_generation → attachment_judge`、
`get_similar_qa → END`、`redirection → END`、`attachment_judge → END`。

### 各节点作用

下表按 `app/workflow/nodes.py` 的 `NODE_SPECS` 顺序给出 14 个节点的职责、主要状态/事件产出与失败兜底（`on_error` / `error_prefix`）；分支走向见上文边表，横切逻辑见下节。

| 节点 | 作用与主要产出 | 失败兜底 |
| --- | --- | --- |
| `skip_connection` | 有 `history_id` 时从 `HISTORY_LOG_URL` 取回历史日志，按白名单节点与保护字段恢复状态，并把 `matched_qa` 映射为 `last_matched_qa`；产出 `final_answer` / `last_matched_qa` / `error`。 | `final_answer=HISTORY_FAILED` |
| `stuff_matched_qa` | 按 `history_id` 中的候选序号从 `candidate_qa` 取回上轮匹配项（先剔除与 `last_matched_qa` 相同的项），复用跳转 / 查询 / 多接口判断；产出 `matched_qa` / `needs_info_query` / `needs_redirection` / `redirection_uri` / `final_answer`。 | 复位 `needs_info_query` / `needs_redirection`，`final_answer=HISTORY_FAILED`；错误前缀「填充匹配qa」 |
| `is_spec_answer` | 按指定知识 ID 取回规则文本并做规则匹配，判断是否属于特定答案场景；产出 `final_answer`（命中为 `OUT_OF_SCOPE`）/ `error`。 | `final_answer=OUT_OF_SCOPE` |
| `attachment_data_extract` | 按 `file_id_list` 读取附件内容；产出 `additional_info` / `final_answer` / `error`，无附件时直接放行。 | `final_answer=ATTACHMENT_FAILED` |
| `preprocess_query` | 并行做问题清洗与极简摘要，抽取 `errinfo` / `inv_id` / `prodname` / `prodid` 与号码（`prodname` / `errinfo` / `inv_id` 均为纯正则硬编码、不经过提示词；`prodid` 与清洗摘要由 LLM；号码为模型抽取优先、文本正则兜底、Redis 历史仅在本轮无号码时回退），报错附件时改用报错正文重写问题；产出 `original_question` / `cleaned_question` / `minimal_question` / `extracted_info` / `cached_phone`。 | 无状态回滚，仅写入 `error`；错误前缀「预处理失败」 |
| `rag_query` | 用 `cleaned_question` 与 `minimal_question` 分别检索 RAG 服务，去重后按相似度降序返回；产出 `retrieved_qa` / `final_answer`（无结果时为 `NO_MATCH`）/ `error`。 | `retrieved_qa=[]`、`final_answer=OUT_OF_SCOPE`；错误前缀「RAG查询失败」 |
| `candidate_select` | 依次做检索结果补充（关键词 / access_key）、规则过滤、过滤规则筛选、LLM 择优（最多 5 个）；产出 `candidate_qa` / `final_answer` / `error`。 | `candidate_qa=[]`、`final_answer=OUT_OF_SCOPE`；错误前缀「候选选择失败」 |
| `get_similar_qa` | 把 `candidate_qa` 组装成 `SearchResultItem`，发 `get_similar_qa` 事件（`search_results`）；`/getSimilarQA` 从该事件取回 `results`。节点只回写 `error`。 | 无状态回滚；错误前缀「获取相似QA」 |
| `qa_match` | 用 LLM 从候选中择优，命中唯一项或走兜底匹配，并据 `metadata` 判断跳转 / 多接口 / 用户信息查询需求；产出 `matched_qa` / `needs_info_query` / `needs_redirection` / `redirection_uri` / `final_answer`。 | 复位 `needs_info_query` / `needs_redirection`，`final_answer=NO_MATCH`；错误前缀「QA匹配失败」 |
| `info_query` | 并发调用用户信息 / 能开接口，为 `matched_qa` 注入 `ref_info`，统一号码口径并写 Redis 历史映射；产出 `matched_qa` / `zc_query_parameter` / `nk_query_parameter` / `cached_phone` / `extracted_info` / `after_info_query`。 | `after_info_query=True`；错误前缀「UserInfo查询失败」 |
| `redirection` | 按 `redirection_uri` 发 `redirection` 事件（含 `access_key` / `cached_phone` / `session_id` / `redirection_uri`），并回写 `access_key` / `cached_phone`。 | `final_answer=OUT_OF_SCOPE` |
| `answer_generation` | 已有 `final_answer` 时直接推送；否则按匹配条目的 SOP 原文与 `ref_info` 调 `LLMService.invoke_stream` 流式生成，逐块发 `answer_chunk`，`api_code` 命中 `YESY_ZJYEBD` 或 `baoyuefei` 时另发 `formTable`；产出 `final_answer` / `access_key` / `attachment_exists`。 | `final_answer=OUT_OF_SCOPE` |
| `attachment_judge` | 据 `attachment_exists` 与最终回答判断是否展示附件：确定性检测答案末尾窗口内的「见附件」族引用（含变体白名单、末尾约束、紧邻否定词排除），不调用 LLM；发 `attachment_judge` 事件（`access_key` / `show_attachment`）；产出 `show_attachment`。 | `show_attachment=False` |
| `multi_api` | 把 `zc_query_parameter` / `nk_query_parameter` 交给外部多接口服务流式生成，可置 `needs_redirection` / `redirection_uri`；产出 `final_answer` / `needs_redirection` / `redirection_uri`。 | `final_answer=OUT_OF_SCOPE` |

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

`make_node` 统一负责：`messages` 事件（`node_state="processing"`）、计时、`node_durations`/`total_duration` 累计、
`logs` 事件、异常兜底与错误日志；上述两类事件恒定写入 `get_stream_writer()`（custom stream），无运行模式分支。
同名节点重复执行以 `#2/#3…` 记录，无次数上限。

### 扩展点

- **加节点**：写 handler → 加一条 `NodeSpec` → 在 `routing.py` 补边；无需新建文件。
- **换实现**：在 `AppContext.__post_init__` 替换服务构造，节点代码零改动；换 LLM 端点改 `INT_LLM_*` / `ANS_LLM_*`，配置备用端点改 `*_FALLBACK_*`，调整重试 / 超时 / 配额 / 缓存 / 熔断改 `Settings.LLM_CALL`，业务层不感知。
- **换附件提取上游**：`FileTools.load_files` 统一调用 `DOC2MD_URL`（doc2md-api 的 `POST /api/v1/convert`，multipart `file`，取响应 `markdown` 字段）；`xls` / `xlsx` 按当前口径跳过。
- **加结构化约束**：在 `invoke_json` 调用点传 `response_model` 或 `schema` 即可启用本地校验与内容级重试，无需改客户端。
- **换配置源**：修改 `Settings`（如接入配置中心），其余层不感知。
- **加外部服务**：通用连接在 `app/infrastructure` 增加客户端并纳入 `AppContext.aclose()`；向量检索 / 甲方查询接口分别在 `app/data_acquisition/vector_retrieval/`、`app/data_acquisition/party_interfaces/` 维护（见两个模块 README）。

## 设计与实现说明

部分客户端自建 `httpx.AsyncClient`；`infrastructure/http.py` 提供共享工厂，`vector_retrieval/client.py` 的 `RAGService` 经 `AppContext` 注入该客户端，`party_interfaces/zc.py` 的客户端由 `AppContext.aclose()` 统一释放。


## 验证

```bash
python -m compileall -q app tests                 # 全量语法检查
pytest -q                                        # 96 个纯逻辑单元测试
ruff check . --select F                          # 错误级静态检查
ruff check app/core app/domain app/workflow app/api app/main.py --select E,F
```

判定标准：`pytest -q` 以 `96 passed` 结束；`ruff check` 以 `All checks passed!` 结束；
`compileall` 静默且退出码为 0 即通过。这三项不依赖外部服务；`tests/test_llm_infrastructure.py` 用假 LLM 覆盖配额、缓存、熔断、备用端点、结构化校验与内容级重试，`tests/manual/` 下的脚本需在上游全部可达后手动执行。

`tests/manual/` 脚本的执行命令与可判定成功信号（成功信号取自脚本 stdout 打印）：

- `python tests/manual/llm_connectivity.py`：出现 `✅ LLM 调用成功！` 视为连通。
- `python tests/manual/sql_api_connectivity.py --api-code <api_code> --phone <phone> [--region-num <region_num>]`：出现 `✅ 用户信息服务调用成功！` 视为连通；`<api_code>` / `<phone>` / `<region_num>` 由部署方提供（属外部依赖）。
- `python tests/manual/ask_smoke.py`：出现 `✅ 流结束` 视为流完整结束。
- `python tests/manual/get_similar_qa_smoke.py`：出现 `✅ 响应状态码: 200` 视为连通。
- `python tests/manual/rule_match_smoke.py`：stdout 出现 `匹配到的索引: [...]` 视为执行完成。
- `tests/manual/look_data.py`：只定义 `retrieved_qa` / `candidate_qa` 样例数据，无 `main` 入口，不单独执行。


