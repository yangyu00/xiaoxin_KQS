# 小信知识问答系统

基于 **FastAPI + LangGraph** 的智能客服问答服务，采用分层架构组织工作流编排与业务服务。

## 项目概述

本仓库是一个「检索 + 匹配 + 业务数据查询 + 流式生成」的客服问答后端：接收自然语言问题（可带附件、历史会话 ID、区域编号），经 LangGraph 状态机编排后，返回供前台客服人员直接使用的回复（`app/services/answer_generation.py` 的系统提示词明确要求「供前台客服人员直接使用」）。仓库不含前端页面、向量检索服务本体、LLM 服务与业务数据库，这些均为通过 `*_URL` 与凭据键指向的外部上游。

一次请求的端到端链路：`app/api/routes.py` 把请求体转成 `initial_state()` 构造的 `GraphState`（33 个键，`total=False`，见 `app/domain/state.py`）；`app/workflow/graph.py` 在 `lifespan` 中把 14 个 `NodeSpec`、9 条条件边与 5 条静态边编译成 `CompiledStateGraph`，入口节点为 `skip_connection`；每个节点由 `app/workflow/handlers.py` 描述「算什么」，由 `make_node` 统一处理计时、`logs` / `messages` 事件与异常兜底；业务算法落在 `app/services/`，两类取数实现按来源落在 `app/data_acquisition/`（向量检索 / 甲方接口），其余外部连接落在 `app/infrastructure/`。`/ask` 以 `text/event-stream` 逐节点推送事件并以 `data: [DONE]` 结束，`/getSimilarQA` 从 `get_similar_qa` 事件取回结果后返回 `SearchResponseData` JSON，`/health` 只返回健康状态。

核心能力：历史会话状态恢复、附件内容抽取与报错附件改写、问题清洗与要素抽取（错误信息 / 资源序号 / 产品名称 / 产品 ID / 号码）、RAG 检索与规则过滤、LLM 候选筛选与 QA 匹配、按匹配条目 `metadata` 触发用户信息查询或多接口、跳转、LLM 流式答案生成与附件展示判断。每个节点的耗时记入 `node_durations` / `total_duration`，同名节点重复执行以 `#2/#3…` 计数，无次数上限。

大模型调用统一收敛在 `app/infrastructure/llm/`：传输层重试与超时、内容级重试、全局 RPM/TPM 配额、响应缓存与并发幂等、熔断与备用端点、结构化输出校验、token 计量；所有 loguru 日志与节点事件通过 `contextvars` 串联同一个 `request_id`，并由 `X-Request-ID` 响应头回写。

外部 HTTP 统一由 `app/infrastructure/http.py` 的共享连接池与 `TimeoutPolicies` 超时表管理，全部依赖经 `AppContext` 显式注入并在 `aclose()` 释放；请求级后台预取任务由 `app/core/tasks.py` 登记，在 HTTP 层 `finally` 统一取消回收，客户端断连不会留下悬挂协程。

运行形态：单进程 FastAPI 应用（`uvicorn app.main:app`），以 Docker 容器常驻（随包 `Dockerfile` 单阶段构建，仅提供运行时 + 依赖层；实际运行的源码由整目录挂载提供）；Python >= 3.11；应用主体的环境变量只在 `app/core/settings.py` 读取，`tests/manual/` 下 2 个连通性脚本例外，直接调用 `os.getenv`；随包 `.env` 与 `.env.example` 共 77 个键（含 SELF_HOST，其中 68 项为必用键、9 项为可选备用端点：INT/ANS/EXEC 各 3 项）；`Settings.validate()` 校验 INT/ANS/EXEC LLM、MinIO、GBase 三组必填项，并检查 `.env` 中 `${SELF_HOST}` 占位符是否已解析，其余键使用代码内默认值。外部上游的键组与缺失行为见「配置约定」的外部依赖清单。

时间口径依赖容器本地时区：全应用唯一的「当前时间」入口是 `app/core/clock.py:now()`（无时区信息的 naive datetime，与上游 `YYYY-MM-DD HH:mm:ss` 口径一致），`app/services/parameters.py` 的 `parse_time_range` / `compute_cycle`、`app/services/answer_generation.py`、`app/agents/middleware.py` 等一律经由它取时；`Dockerfile` 固定 `TZ=Asia/Shanghai`，`settings.py` 未提供 `TZ` 应用配置项，部署时需确认该时区与业务口径一致。


## 目录结构

```
xiaoxin_kqs/
├── app/
│   ├── main.py                  # create_app() 工厂：只组装
│   ├── bootstrap.py             # 应用装配根：AppContext 单点组装各层依赖
│   ├── api/                     # HTTP 契约：schemas.py / routes.py
│   ├── core/                    # settings / defaults / clock / logging / tracing / messages / tasks / stream_events / prompt_render / log_context
│   ├── data_acquisition/        # 数据获取层：两类取数按来源分模块（见其 README）
│   │   ├── vector_retrieval/    #   A：Milvus 中间件 / 向量检索，含 metadata 契约
│   │   └── party_interfaces/    #   B：甲方接口 zc / nk / GBase
│   ├── domain/                  # GraphState / NodeName / rule_conditions / zhice_params
│   ├── workflow/                # graph / routing / nodes / handlers / tracking
│   ├── services/                # 业务算法：匹配 / 候选 / 生成 / 信息查询编排 / 参数组装 / 流式输出
│   ├── infrastructure/         # Redis / MinIO / HTTP / ttl_cache / 文件与号码工具 / LLM 客户端
│   │   └── llm/                #   调用能力域：配额 / 缓存 / 熔断 / 结构化校验 / 重试
│   └── resources/               # 通用知识等静态数据
├── tests/                       # 纯逻辑单元测试（无需外部服务；含 test_refactor_p0/p2.py 整改回归）
│   └── manual/                  # 需外部服务的手动连通性 / 冒烟脚本
├── scripts/                     # check_lock.py 锁校验 / relock.sh 重新解析锁
├── .github/workflows/ci.yml      # CI：语法 / 锁一致性 / ruff / pytest
├── .dockerignore                # 构建上下文排除清单
├── .gitignore                   # 版本控制排除规则
├── pyproject.toml
├── requirements.lock.txt        # 生产锁：66 个包的精确版本与 sha256
├── requirements-dev.lock.txt    # 开发锁：71 个包（生产锁 + 开发包）
├── Dockerfile                   # 单阶段：运行时 + 依赖层，/app 为空挂载点（不含 compose 编排）
├── run.sh                       # 一键运行 / 导入 / 重建 / 探活编排脚本
├── how_to_run.txt               # 运行说明
├── .env                         # 随包交付的配置，共 77 个键（含 SELF_HOST）
└── .env.example                 # 字段模板，用于换环境时对照
```

`tests/manual/` 由 pytest 的 `norecursedirs` 排除，不会被误收集去连真实服务。

## 快速开始

运行环境：`pyproject.toml` 的 `requires-python = ">=3.11"` 无上界；实际镜像、
锁文件与主交付归档统一按 **Python 3.12** 口径（详见「依赖与锁文件」）。依赖的精确版本
由锁文件固定，不再从 `pyproject.toml` 动态解析。

```bash
pip install --require-hashes -r requirements-dev.lock.txt
uvicorn app.main:app --host 0.0.0.0 --port 23333
```

`.env` 已随包提供。本机地址通过 `SELF_HOST` 注入，换服务器无需改动任何配置，
详见「换服务器配置：SELF_HOST」。
外部固定地址（LLM / GBase / ZC 等）与凭据仍按 `.env.example` 对照填写。

> 服务依赖外部 LLM、Redis、GBase、MinIO 与 RAG 服务。启动时会校验必填配置，
> 缺失会以明确的错误信息阻断，而不是在运行中途抛出 `KeyError`。

### 依赖与锁文件

`pyproject.toml` 的 `dependencies` 声明**兼容范围**（每项都有上下界），
`requirements.lock.txt` / `requirements-dev.lock.txt` 固定**实际安装的精确版本**：
由 `uv` 按 `--python-version 3.12`（与 `Dockerfile` 的 `python:3.12-slim`、主交付归档的
Python 3.12.12 运行时一致）解析出全部传递依赖，并为每个包写入所有发布件的 sha256 hash。

| 文件 | 用途 |
| --- | --- |
| `requirements.lock.txt` | 源码重建镜像唯一安装源：66 个包，含运行时全部传递依赖 |
| `requirements-dev.lock.txt` | 本地开发与 CI：上述 66 包 + `pytest` / `ruff` 等 5 个开发包（共 71 包）；以生产锁为约束生成，公共包版本完全一致 |

两处都强制 `--require-hashes`：`Dockerfile` 的依赖层、本地安装命令。
pip 会拒绝任何未出现在锁中或 hash 不匹配的包，构建期不再从 `pyproject.toml`
动态读取依赖清单，因此同一份提交在任何时间、任何机器上构建出的依赖组合一致。

升级依赖的标准流程：

```bash
# 1. 修改 pyproject.toml 中对应依赖的上下界
# 2. 重新解析并提交两份锁文件
UV_DEFAULT_INDEX=https://mirrors.cloud.tencent.com/pypi/simple ./scripts/relock.sh
# 3. 校验（脚本末尾已自动执行一次）
python scripts/check_lock.py
git add pyproject.toml requirements.lock.txt requirements-dev.lock.txt
```

`scripts/check_lock.py` 为纯标准库实现、离线可跑，校验四件事：声明的每个包在锁中
存在且版本满足上下界、每个锁条目都带 sha256、两份锁的公共包版本一致、生产锁不混入
dev 专用包。

基础镜像 `python:3.12-slim` 仍随官方 tag 更新；若要连基础镜像层也完全固定，可在
`Dockerfile` 的 `FROM` 后追加已验证的 `@sha256:<digest>`，并按同样流程重新构建验收。

> **不要用 `docker build -t xiaoxin-kqs:v2`**，会覆盖已 load 的
> 主交付镜像 tag。

### 启动前置与顺序

服务为单进程 FastAPI 应用，由 `uvicorn app.main:app` 启动。`lifespan` 内依次执行
`Settings.validate()` 与 `AppContext.startup()`：前者校验必填配置，后者**非阻断地**建立 GBase
连接池并按 `WARMUP_ON_STARTUP` 并发调用三个 LLM 客户端各一次。启动期仅访问 GBase（`GBASE_HOST` / `GBASE_PORT`）与三个 LLM 端点（`INT_LLM_BASE_URL` / `ANS_LLM_BASE_URL` / `EXEC_LLM_BASE_URL`）；
Redis（`REDIS_HOST` / `REDIS_PORT`）、MinIO、`RAG_SERVICE_URL` 等其余外部端点在请求期按需访问，
`AppContext.startup()` 不探测其可达性。配置缺项时 `validate()` 以 `RuntimeError` 阻断启动；
**GBase 建连或 LLM 预热失败不再阻断进程**：前者降级为惰性重连（`connect()` 幂等，请求期与 `/ready` 的
`probe()` 会重试，恢复后自动回到 ready），后者只记 WARNING 并登记到 `AppContext.startup_degraded`，
由 `/ready` 的 `startup.degraded` 暴露；该快照带时间戳，TTL（`STARTUP_DEGRADED_TTL_SECONDS`）到期后 `/ready` 按标签做一次短超时重探，恢复即自动清除，失败则刷新时间戳等待下个周期。启动成功的判定信号仍是 `GET /health` 返回
`{"status":"healthy","service":"knowledge-qa-system"}`；编排系统应以 `/ready` 控制流量接入，
上游抖动不应触发容器重启。
- 常驻方式：采用 Docker 容器常驻。仓库提供 `Dockerfile`（单阶段构建）与 `uvicorn app.main:app` 的前台单进程启动命令；不含 compose 编排文件，多容器编排由部署方自行补充，构建与运行命令见下节。

### Docker 常驻

随包 `Dockerfile` 为单阶段构建（基础镜像 `python:3.12-slim`，`requires-python >= 3.11`
无上界、3.12 满足；与主交付归档的 3.12 运行时同大版本），**只把 `requirements.lock.txt`
复制进镜像**用于 `pip install --require-hashes` 联网安装锁定版本：镜像内 `/app` 是空挂载点，
不携带 `app/` 源码、`pyproject.toml` / `README.md`、`logs/` 与 `.env`，也不创建应用用户 / 不设 `USER`。
实际运行的源码、配置、日志与进程身份全部由「整目录挂载 + `--user` 覆盖」提供；不带 `-v` 直接
`docker run` 会因找不到 `app` 包启动失败（fail fast），这是预期，不是自包含镜像。构建上下文由
`.dockerignore` 收窄为仅 `requirements.lock.txt`，凭据与源码不进 daemon。

```bash
docker build -t xiaoxin-kqs:src .          # 运行时+依赖态（须带 -v 启动），勿用 xiaoxin-kqs:v2
docker run -dit --name xiaoxin_kqs -p 23333:23333 \
  --user "$(id -u):$(id -g)" \
  --security-opt seccomp=unconfined \
  -v "$(pwd):/app" \
  -e "SELF_HOST=$(hostname -I | cut -d' ' -f1)" \
  --restart unless-stopped \
  xiaoxin-kqs:src
```

上面是联网重建路径；离线部署改用主交付归档 `docker load -i xiaoxin-kqs-v2.tar` +
`./run.sh`（使用 `xiaoxin-kqs:v2`），启动参数两条路径相同，仅镜像 tag 不同。
主交付归档属外部依赖：获取渠道 / 责任人：待部署方填写（仓库不含该归档）；
缺失时该离线路径不可执行，改用 `./run.sh build` 联网重建。

一键运行用 `./run.sh`（镜像需提前手动 `docker load -i <归档>.tar` 导入，脚本直接用已有镜像启动）或 `./run.sh build`
（自行构建并启动），详见 `how_to_run.txt`。脚本默认参数可由 `IMAGE_TAG`（默认 `xiaoxin-kqs:v2`）/ `BUILD_IMAGE_TAG`（默认 `xiaoxin-kqs:src`）/ `ARCHIVE`（默认 `xiaoxin-kqs-v2.tar`）/ `CONTAINER`（默认 `xiaoxin_kqs`）/ `PORT`（默认 `23333`）/ `STARTUP_CHECK_SECONDS`（默认 `120`）/ `NO_HEALTH` / `SELF_HOST` 环境变量覆盖（`NO_HEALTH=1` 启动后跳过 `/health` 等待）。三条固定约束：
容器内进程 uid/gid 与执行脚本的用户一致、`--security-opt seccomp=unconfined`、
整个项目目录直接挂载到 `/app`（可写）。

配置注入口径：`app/core/settings.py` 以 `load_dotenv(BASE_DIR / ".env", override=False)`
读取 `/app/.env`（随整个项目挂载进入容器），已注入的环境变量优先，因此也可用
`docker run --env-file .env`；但随包 `.env` 有 1 个带引号的值，`--env-file` 会把引号
按字面带入，故推荐挂载方式。`run.sh` 启动前会以运行者身份 `mkdir -p logs`，
供 loguru 写 `/app/logs/app.log`。
本机地址口径见「换服务器配置：SELF_HOST」：`.env` 内本机上游（`MINIO_HOST` 除外，写死固定 IP）统一写 `${SELF_HOST}`，
`./run.sh` 自动注入部署机 IP；手动 `docker run` 需照上面的命令自行加 `-e SELF_HOST=<部署机IP>`。
容器暴露 `23333`（`API_PORT` 默认值），内置 `HEALTHCHECK` 轮询 `GET /health`。

离线分发与自行构建：本仓库不含预置镜像归档；如需导出，执行 `docker save -o xiaoxin-kqs-v2.tar xiaoxin-kqs:v2`，或用 `docker save xiaoxin-kqs:v2 | gzip > xiaoxin-kqs-v2.tar.gz` 压缩外层（`docker load` 会自动识别 gzip 流）。内部 `<layer>/layer.tar` 必须是未压缩 tar，不能单独 gzip 它，否则 `diffID` 校验会失败。需要交叉构建时给 `docker build` 加 `--platform linux/amd64`；镜像标签可用 `IMAGE_TAG` 环境变量覆盖（`./run.sh build` 支持）或直接改 `-t` 参数。

Redis、GBase、MinIO、RAG 与各 `*_URL` 上游由部署方在容器外提供。

#### 镜像与源码脱钩（设计意图）

**这是本仓库刻意采用的部署形态，不是待修的缺陷**：镜像与运行中的源码是两份独立来源，通过
`-v "$(pwd):/app"` 整目录可写挂载组合在一起，目的就是**改代码 / 改配置后重启容器即可生效，不用重建或重新导入镜像**。

分工如下：

| 来源 | 提供什么 | 何时变更 |
| --- | --- | --- |
| 镜像（`xiaoxin-kqs:v2` 主交付归档 / `xiaoxin-kqs:src` 联网重建态） | Python 3.12 运行时、`ENV TZ=Asia/Shanghai`、按 `requirements.lock.txt` 以 `--require-hashes` 安装的依赖层、镜像内 `HEALTHCHECK`；仓库内镜像的 `/app` 为空挂载点、不设 `USER` | 仅当 `pyproject.toml` / 两份锁文件 / `Dockerfile` / 基础镜像 / 系统库变更时，用 `./run.sh build` 重建（`src` tag 与 `v2` 启动参数相同，仅 tag 不同） |
| 宿主机项目目录（挂载到 `/app`） | 实际运行的 `app/` 源码、`.env`、`.env.example`、`logs/`、`tests/`、`scripts/` | 随时可直接编辑 |

关键点与口径：

- **以整目录挂载为唯一源码来源**：`Dockerfile` 不再 `COPY app/`，镜像内 `/app` 为空挂载点，不存在「镜像内源码被遮蔽」；主交付归档（外部）L3 层自带的完整源码仍会被 `-v` 覆盖，属无害冗余。因此宿主机项目目录必须完整——`run.sh` 启动前会校验 `.env` 与 `app/` 存在，并回显「项目挂载：<项目根> -> /app（可写；改源码 / .env 后重启容器生效）」；自包含归档也不能代替宿主机目录。
- **日常改动只需重启**：修改 `app/` 下任意代码、`.env` 配置、`HEARTBEAT_INTERVAL_SECONDS` 一类常量后，执行 `docker restart xiaoxin_kqs`（或 `./run.sh stop && ./run.sh start`）让 uvicorn 重新加载挂载卷内容即可；`--restart unless-stopped` 是容器的自动重启策略，不影响这条手动路径。
- **日志随挂载卷持久化**：loguru 写 `/app/logs/app.log`，删容器不丢数据；排障时 `X-Request-ID` 响应头与日志中的 `request_id` 一致。
- **排障要认两份来源**：镜像内依赖层与挂载卷内源码彼此独立，出现「代码已改但行为未变」或版本不符时，用 `docker inspect <容器>` 核对 `Mounts`、`./run.sh image` 核对镜像 `RepoTags` / `Entrypoint` / `Cmd`；改依赖必须重建镜像，只重启容器不会更新依赖层。
- **身份只由 `--user` 决定**：镜像不创建 `app` 用户、不做 `chown`、不设 `USER`（默认 root），由 `--user "$(id -u):$(id -g)"` 覆盖为运行者；挂载卷内文件属主本就是运行者，天然可写，`logs/` 由 `run.sh` 启动前以运行者身份 `mkdir -p` 创建。
- **不动契约面**：`Dockerfile` 保持单阶段构建目标不变（与「拆镜像构建目标」是两件事），`run.sh` 三条固定约束（uid/gid 一致、`--security-opt seccomp=unconfined`、整目录挂载）、`.env` 77 键集合与 `SELF_HOST` 注入口径均不变。

## 换服务器配置：SELF_HOST

### 为什么需要它

本机上游地址（Redis / RAG / xxa / doc2md 所在宿主机）由 `.env.example` 中
8 处 `${SELF_HOST}` 引用（`REDIS_HOST`、`RAG_SERVICE_URL`、
`QUERY_KNOWLEDGE_BY_IDS_URL`、`API_CODE_EXTEND_URL`、
`HISTORY_LOG_URL`、`KEYWORDS_URL`、`KNOWLEDGE_IDS_BY_KEYWORD_URL`、`DOC2MD_URL`），
由 `run.sh` 注入部署机 IP。应用跑在 Docker bridge 容器里，容器内 `localhost` 指向容器自身，
连不到宿主机服务，不能写成 `127.0.0.1`。

`MINIO_HOST` 与其余外部上游（大模型、GBase、ZC 规则）是**外部固定上游**：
`MINIO_HOST` 在 `.env` / `.env.example` 中写死实际 IP，不写 `${SELF_HOST}`，
不随部署机变化；`Settings.validate()` 会拒绝 `${SELF_HOST}` 占位与空值。
换服务器时只需处理 `SELF_HOST`，但仍需确认该固定 IP 上的 MinIO 服务可达。

### 做法

1. `.env` 以唯一开关 `SELF_HOST=` 提供部署机地址，本机地址写为 `${SELF_HOST}`，
   配置文件不含随部署机变化的本机 IP；`MINIO_HOST` 属外部固定上游，写死实际 IP，
   不写 `${SELF_HOST}`。
2. `run.sh` 启动时自动探测部署机 IP 并以 `-e SELF_HOST=<ip>` 注入容器。优先级：
   显式 `SELF_HOST=<IP>` > `.env` 里填的值 > `ip -4 route get 1.1.1.1` 的 src >
   `hostname -I` 第一个地址；全部失败则报错退出。随包 `.env` 的 `SELF_HOST` 已填值，
   此时自动探测仅用于比对：探测值与填值不一致会打告警但不阻断，按填值优先。
3. `load_dotenv(..., override=False)` 保证注入值优先，`python-dotenv>=1.0` 展开 `.env`
   中的 `${SELF_HOST}`；`app/core/settings.py` 的 `_str()` 再做一次占位符解析，支持
   `--env-file` / `os.environ` 直接注入字面量的场景。
4. `Settings.validate()` 在启动期检查本机地址：残留 `${`、为空或变成 `http://:port/...`
   即报错并提示注入 `SELF_HOST`，不会带病运行到请求期；并单独校验 `MINIO_HOST`
   为固定地址（拒绝 `${SELF_HOST}` 占位与空值）。

### 换服务器怎么用

| 场景 | 操作 |
| --- | --- |
| 常规（推荐） | 把 `.env` 的 `SELF_HOST` 留空后直接 `./run.sh`，自动探测新机器 IP，配置一行都不用改 |
| 随包 `.env` 已填 `SELF_HOST` | 换服务器需更新该行（或清空走自动探测）；探测值不一致时 `run.sh` 会告警 |
| 多网卡 / 探测不准 | `SELF_HOST=134.84.27.39 ./run.sh` |
| 手动 `docker run` | 加 `-e SELF_HOST=134.84.27.39`（或用上节命令的自动探测写法） |
| 不用 Docker、本地 uvicorn | `export SELF_HOST=134.84.27.39` 后启动，或给 `.env` 的 `SELF_HOST` 填值 |
| 只想改一行 | 把 `.env` 里 `SELF_HOST=` 填成实际 IP |

优先级：**`-e` / `export` > `.env` 中填值 > `run.sh` 自动探测**。

### 注意事项

- 上游服务需监听 `0.0.0.0`（或部署机 IP）；若只绑定了旧网卡地址，换机器后服务本身仍要调整。
- `MINIO_HOST` 是写死的固定地址，不参与 `SELF_HOST` 插值；换机器不改这一行，但需确认该地址可达。
- `docker run --env-file .env` 会把 `${SELF_HOST}` 当字面量注入，此时配置层的第二层解析兜底，
  但仍需同时提供 `SELF_HOST`；推荐按上文挂载 `.env` 的方式。
- `.env` 内含明文凭据，请按仓库口径保管，覆盖配置文件前建议备份。


## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/ask` | 流式问答（SSE，逐节点推送 logs / 结果事件） |
| `POST` | `/getSimilarQA` | 相似问题检索，返回 `SearchResponseData` |
| `GET` | `/health` | 存活探针：进程已起来，不探测外部依赖 |
| `GET` | `/ready` | 就绪探针：探测 GBase / Redis 连通性、暴露启动期预热降级与治理状态，异常返回 503 |

请求与响应形状：

- `POST /ask` 请求体为 `QuestionRequest`：`question`（必填）、`history_id`、`file_id_list`、
  `attachment`、`create_time`、`userId`（别名，对应内部 `user_id`）、`region_num`、
  `include_999`（默认 `True`）、`session_id`。响应为 `text/event-stream`，每条事件一行
  `data: {json}`；事件 `type` 包括 `messages`、`logs`、`answer_chunk`、`attachment_judge`、
  `redirection`、`formTable`，流以 `data: [DONE]` 结束。节点间长时间无事件时按
  `app/api/routes.py` 的 `HEARTBEAT_INTERVAL_SECONDS`（15 秒）插一行 `: keep-alive` SSE 注释保持链路活跃，
  注释行不是业务事件、不进 `data:` 通道。若反向代理按 idle timeout 掐断 SSE，需改 `app/api/routes.py` 的 `HEARTBEAT_INTERVAL_SECONDS` 常量并重启进程。客户端断连或工作流异常时，生成器在
  `finally` 中取消在途取数、关闭工作流流并回收本请求登记的全部后台任务。
- `/ask` 事件形状：`messages` 含 `type` / `current_node` / `node_state` / `output` / `request_id`；`logs` 含 `type` / `current_node` / `node_duration` / `total_duration` / `request_id` 及 `NodeSpec.emit` 声明的状态字段（由 `app/workflow/tracking.py` 的 `make_node` 发射）；`app/agents/event_adapter.py` 是 `multi_api` 分支的唯一事件翻译点，把 agent 的 `tool_monitor` / `redirection` / `warning` / `error` 转成冻结的 `logs` / `answer_chunk` 事件（含 `type` / `current_node` / `content`）发射；`answer_chunk` 含 `type` / `current_node` / `content` / `request_id`；`formTable` 含 `type` / `answerType` / `content`，由 `answer_generation` 在 `api_code` 命中 `YESY_ZJYEBD` 或 `baoyuefei` 时发射。
- 事件发射口径：`make_node` 通过 `get_stream_writer()` 把 `logs` 事件、以及 `description` 非空时的 `messages` 事件写入 LangGraph custom stream，不区分运行模式；`/ask` 与 `/getSimilarQA` 均固定以 `stream_mode="custom"` 消费。节点异常仍由 `logger` 记录业务日志。`messages` / `logs` / `answer_chunk` 事件均带 `request_id`，与响应头 `X-Request-ID`、所有 loguru 日志（patcher 自动注入）使用同一个值。
- LLM 调用口径：客户端独立在 `app/infrastructure/llm/`（`LLMService`），业务层只调 `invoke_json` / `invoke_text` / `invoke_stream` 三个公共方法。正常返回不向 custom stream 推送「大模型输入 / 输出」调试信息；成功调用记录一次「模型 / 端点 / 请求ID / 尝试次数 / 耗时 / token 用量」日志，调用异常、JSON 不可解析、结构校验失败、文本响应为空或流式生成中断时，把 `system_prompt`、`user_input`、原始返回、已生成内容、模型与端点、异常堆栈写入错误日志（不记录 api_key）；长上下文由 `app/core/log_context.py` 统一保留首尾、截断中段（默认 2000 字符），避免故障期一次抖动产生多条超长 ERROR。文件 sink 默认 `INFO` 级，需要完整调试信息时由部署方通过 `configure_logging(file_level="DEBUG")` 显式开启。
  - **传输层**：按 `LLM_MAX_RETRIES` 指数退避 + 抖动重试，仅对连接失败 / 超时 / 429 / 5xx 生效，4xx 与未分类异常不重试；SDK 自带重试显式关闭，避免叠加放大。整体超时与流式单 chunk 读超时均可配置。
  - **内容层**：`LLM_CONTENT_RETRIES` 控制 JSON 不可解析 / 空文本 / 结构校验失败后的二次调用，把失败原因回注到 user_input；耗尽后仍走原有兜底（`fallback` / 空串）。
  - **配额与复用**：`LLM_RPM` / `LLM_TPM` 是进程级共享的双令牌桶，按真实 usage 结算；`LLM_RATE_LIMIT_MAX_WAIT`（默认 60 秒）限制单次调用为配额排队的最长时间，超限抛 `TimeoutError` 走原有兜底，不无限挂起；`LLM_CACHE_*` 控制响应缓存（LRU + TTL），并发的相同 prompt 由 singleflight 合并为一次上游请求；流式不缓存。
  - **熔断与备用**：`LLM_CB_*` 控制连续失败阈值 / 恢复时间 / 半开试探数，熔断打开时切 `*_FALLBACK_*` 备用端点（三项齐全才启用），无备用则快速失败。
  - **结构化输出**：`invoke_json` 可传 `response_model`（pydantic）或 `schema`（JSON Schema），本地严格校验并把 Schema 作为提示注入；已接入 `qa_matching._select_best_match_from_candidates` 与 `candidate_selection.select_candidates`，其余调用点可渐进接入。
  - 流式仅在首包前失败时重试；已推送内容后的断流直接抛错，避免前端收到重复答案。失败兜底不变：异常最终上抛由 `make_node` 统一兜底。
- `POST /getSimilarQA` 请求体为 `SearchRequest`（`query` 必填、`region_num` 可选），
  响应模型 `SearchResponseData`：`query` / `results` / `total` / `search_time_ms`。
- `GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`，是启动成功的判定信号，也是容器内 `HEALTHCHECK` 的轮询目标。
- `GET /ready` 返回 `status`（`ready` / `degraded` / `not_ready`）、`service`（`knowledge-qa-system`）、`checks`（`gbase` / `redis` 短超时探活；`gbase` 含惰性重连）、`startup`（`degraded`：启动期 LLM 预热失败的标签列表，如 `["INT_LLM"]`；带 TTL 的快照，到期重探成功后自动清除，不必重启实例）、`llm_rate_limit`、`agent_governance`、`llm_cache` 三类进程内状态；`AppContext` 尚未初始化时返回 `not_ready` 并带 `reason`；`checks` 有假值或 `startup.degraded` 非空时返回 503 且 `status=degraded`，但**不表示进程该被重启**，编排系统可用它控制流量接入。不做「每次 /ready 都实时 LLM 探活」，只在降级标签 TTL 到期时重探一次，避免把就绪探针变成上游压测。

`/ask` 的对外字段为 `userId`（`Field(alias="userId")`），内部字段为 `user_id`；
`QuestionRequest.model_config` 启用 `populate_by_name=True`。

## 配置约定

- 应用主体的环境变量只在 `app/core/settings.py` 读取，业务代码不调用 `os.getenv`；`tests/manual/llm_connectivity.py` 与 `sql_api_connectivity.py` 例外，直接调用 `os.getenv`。
- `.idea/` 随 tarball 存在（9 个文件），但由 `.gitignore` 排除版本控制；`.env.example` 是换环境时的字段模板。


必填配置与缺失行为（`Settings.validate()` 逐项检查，缺一即在启动阶段抛
`RuntimeError`）：

| 键组 | 检查内容 | 缺失行为 |
| --- | --- | --- |
| `INT_LLM_*` / `ANS_LLM_*` / `EXEC_LLM_*` | `BASE_URL` / `API_KEY` / `MODEL_NAME` 三者非空 | 阻断启动 |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | 两者非空 | 阻断启动 |
| `GBASE_USER` / `GBASE_PASSWORD` | 两者非空 | 阻断启动 |

其余键在 `Settings` 中均带默认值，缺失不阻断启动。


非必填键的键名与代码内默认值（`app/core/settings.py`；缺失时使用该值）：

| 键组 | 键名（默认值） | 缺失行为 |
| --- | --- | --- |
| 服务运行 | `API_HOST`(0.0.0.0)、`API_PORT`(23333)、`WARMUP_ON_STARTUP`(true) | 使用代码内默认值，不阻断启动 |
| 运行模式 | `RUN_MODE`(PROD；取值 DEV / TEST / PROD) | 默认 PROD，避免漏配时把调试语句带进生产；`Settings.validate()` 在非 PROD 时发 `RuntimeWarning` |
| 意图 / 答案 / Executor LLM | `INT_LLM_TEMPERATURE`(0.1)、`ANS_LLM_TEMPERATURE`(0.1)、`EXEC_LLM_TEMPERATURE`(0.1)；三组 `BASE_URL` / `API_KEY` / `MODEL_NAME` 默认空串 | 三组 `BASE_URL` / `API_KEY` / `MODEL_NAME` 由 `validate()` 检查，缺一即阻断启动；温度项使用默认值 |
| 大模型调用策略（传输层） | `LLM_TIMEOUT`(60)、`LLM_STREAM_READ_TIMEOUT`(60)、`LLM_MAX_RETRIES`(2)、`LLM_RETRY_BACKOFF_BASE`(0.5)、`LLM_RETRY_BACKOFF_MAX`(8)、`LLM_RETRY_JITTER`(0.25)、`LLM_MAX_TOKENS`(0 = 不下发) | 使用代码内默认值，不阻断启动；INT / ANS / EXEC 三类模型共用一份 `LLM_CALL` 策略 |
| 全局配额 | `LLM_RPM`(0 = 不限)、`LLM_TPM`(0 = 不限)、`LLM_RATE_LIMIT_MAX_WAIT`(60 秒) | 进程级共享令牌桶；主 / 备用端点共用，按真实 usage 结算；排队超过最大等待时间即抛错走兜底 |
| 响应缓存 | `LLM_CACHE_ENABLED`(true)、`LLM_CACHE_TTL`(300 秒)、`LLM_CACHE_MAX_ENTRIES`(512) | 非流式调用复用结果；并发相同 prompt 始终做 singleflight 去重；流式不缓存 |
| 内容级重试 | `LLM_CONTENT_RETRIES`(1) | JSON 不可解析 / 空文本 / 结构校验失败后的二次调用次数，0 关闭 |
| 熔断 | `LLM_CB_FAILURE_THRESHOLD`(5)、`LLM_CB_RECOVERY_TIMEOUT`(30 秒)、`LLM_CB_HALF_OPEN_MAX`(1) | 统计整次逻辑调用的成败；打开后切备用端点或快速失败 |
| 备用端点（可选） | `INT_LLM_FALLBACK_BASE_URL` / `_API_KEY` / `_MODEL_NAME`、`ANS_LLM_FALLBACK_BASE_URL` / `_API_KEY` / `_MODEL_NAME`、`EXEC_LLM_FALLBACK_BASE_URL` / `_API_KEY` / `_MODEL_NAME`（默认空串） | 三项齐全才启用熔断切换；配置不全只打 warning，不阻断启动 |
| 结构化输出 | `LLM_STRUCTURED_PROMPT_HINT`(true) | 是否把 JSON Schema 作为输出约束注入 system prompt；关闭后本地校验仍生效 |
| Agent 对齐开关（可选 env 注入） | `AGENT_LLM_MAX_RETRIES`(0)、`AGENT_FALLBACK_ON_FIRST_ERROR`(false) | 两项由 `Settings.LLM_CALL` 装配，不列入 `.env` / `.env.example` 的 77 键集合；缺失使用代码内默认值，不阻断启动 |
| Redis | `REDIS_HOST`(localhost)、`REDIS_PORT`(6379)、`REDIS_DB`(0)、`REDIS_PASSWORD`(空串转 `None`)、`REDIS_MAX_CONNECTIONS`(10)、`REDIS_DEFAULT_EXPIRE`(1800) | 使用代码内默认值，不阻断启动 |
| MinIO | `MINIO_HOST`(localhost；部署态写死实际 IP，不写 `${SELF_HOST}`)、`MINIO_PORT`(9000)、`MINIO_SECURE`(false)；`MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` 默认空串 | 密钥两项由 `validate()` 检查，缺失阻断启动；`MINIO_HOST` 的占位符 / 空值同样阻断启动；其余使用默认值 |
| GBase | `GBASE_HOST`(localhost)、`GBASE_PORT`(5258)、`GBASE_DB`(opera)；`GBASE_USER` / `GBASE_PASSWORD` 默认空串 | 用户 / 密码两项由 `validate()` 检查，缺失阻断启动；其余使用默认值 |
| 外部端点 | `RAG_SERVICE_URL`、`QUERY_KNOWLEDGE_BY_IDS_URL`、`ZC_USER_INFO_API_URL`、`ZHICE_STAFF_NO`(00000000)、`API_CODE_EXTEND_URL`、`HISTORY_LOG_URL`、`KEYWORDS_URL`、`KNOWLEDGE_IDS_BY_KEYWORD_URL`、`NK_BALANCE_*` / `NK_BAOYUEFEI_*`（逐键默认值：`RAG_SERVICE_URL` / `QUERY_KNOWLEDGE_BY_IDS_URL` 为 `http://localhost:8001`，`ZC_USER_INFO_API_URL` 为 `http://localhost:8002`，`API_CODE_EXTEND_URL` / `HISTORY_LOG_URL` / `KEYWORDS_URL` / `KNOWLEDGE_IDS_BY_KEYWORD_URL` 为 `http://localhost:8005`，`DOC2MD_URL` 为 `http://localhost:23345/api/v1/convert`）、`INFO_QUERY_TIMEOUT`(300)、`DOC2MD_URL`、`DOC2MD_TIMEOUT`(360) | 使用代码内默认值，不阻断启动；实际上游地址由部署环境提供；`NK_BALANCE_*` / `NK_BAOYUEFEI_*` 六键默认空串、缺失不阻断启动（属外部依赖，获取渠道 / 责任人：待部署方填写；仓库不提供取值）；`NK_*` 与 `EXEC_LLM_BASE_URL` 属外部固定上游，不写 `${SELF_HOST}` |
上述上游地址与凭据属外部依赖，由部署环境提供；本文档不列取值。
全部配置项共 77 个键（含 `SELF_HOST`；68 项必用 + 9 项备用端点：INT/ANS/EXEC 各 3 项），键名与本地占位值见 `.env.example`（其键集合与随包 `.env` 一致）；`SELF_HOST` 由 `run.sh` 注入部署机 IP，`.env.example` 中 8 处本机地址以 `${SELF_HOST}` 引用它（`MINIO_HOST` 为写死的固定地址，不参与插值）。`Settings` 对未提供的键使用 `app/core/settings.py` 内声明的默认值，`validate()` 除上表三组外，还会检查本机地址占位符是否已解析、`MINIO_HOST` 是否为有效固定地址，并在 `RUN_MODE != PROD` 时发 `RuntimeWarning`。

**GraphState 键清单（33 个，`app/domain/state.py`）**：`initial_state()` 构造的初始状态为
`history_id=None`、`file_id_list=None`、`user_id=None`、`create_time=None`、`session_id=None`、
`cached_phone=""`、`region_num=None`、`include_999=True`、`just_get_similar_qa=False`、
`access_key=""`、`current_node=""`、`original_question=<question>`、`additional_info=<attachment>`、
`cleaned_question=""`、`minimal_question=""`、`extracted_info={}`、`retrieved_qa=[]`、
`candidate_qa=[]`、`matched_qa=[]`、`last_matched_qa=[]`、`needs_redirection=False`、
`redirection_uri=None`、`needs_info_query=False`、`zc_query_parameter={}`、
`nk_query_parameter={}`、`after_info_query=False`、`is_multi_api=False`、`final_answer=None`、
`attachment_exists=False`、`show_attachment=False`、`error=None`、`node_durations={}`、
`total_duration=0.0`；键的类型声明见 `app/domain/state.py`，`TypedDict(total=False)`。

`preprocess_query` 启动的「时间解析 LLM」预取任务与 `rag_query` / `candidate_select` /
`qa_match` 重叠执行，由 `info_query` 收割。任务句柄只放在 `app/core/tasks.py` 的请求级
contextvars 槽中，不进入 `GraphState`：状态保持为可序列化纯数据；历史快捷路径不经过
`preprocess_query` 时槽为空，`info_query` 回退本地解析；任务回收统一由
`cancel_request_tasks()` 负责。


外部依赖取值清单（属外部依赖；只列键名与缺失行为，不列取值）：

| 外部依赖键组 | 缺失行为 | 获取渠道 / 责任人（占位） |
| --- | --- | --- |
| `INT_LLM_*` / `ANS_LLM_*` 的 `BASE_URL` / `API_KEY` / `MODEL_NAME` | `Settings.validate()` 报缺项，`lifespan` 抛 `RuntimeError` 阻断启动 | （待部署方填写；仓库不提供取值） |
| `EXEC_LLM_*` 的 `BASE_URL` / `API_KEY` / `MODEL_NAME` | `Settings.validate()` 报缺项，`lifespan` 抛 `RuntimeError` 阻断启动 | （待部署方填写；仓库不提供取值） |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`、`GBASE_USER` / `GBASE_PASSWORD` | 同上，阻断启动 | （待部署方填写；仓库不提供取值） |
| `GBASE_HOST` / `GBASE_PORT`、`REDIS_HOST` / `REDIS_PORT`、`RAG_SERVICE_URL` 及 `settings.py` 中其余 `*_URL` 端点 | `Settings` 使用代码内默认值，不阻断启动 | （待部署方填写；仓库不提供取值） |
| `NK_BALANCE_*` / `NK_BAOYUEFEI_*` 的 `BASE_URL` / `CLIENT_ID` / `CLIENT_SECRET`（`app/core/settings.py` 声明，`app/data_acquisition/party_interfaces/nengkai/client.py` 从 `Settings` 读取） | 缺失或不可达时该业务请求无法到达上游，`InfoQueryService._safe_query` 把异常转成「查询失败: ...」/「执行异常: ...」文本回填 `ref_info`（推断，属外部依赖） | （待部署方填写；仓库不提供取值） |

`INT_LLM_FALLBACK_*` / `ANS_LLM_FALLBACK_*` / `EXEC_LLM_FALLBACK_*` 同属外部依赖但为可选项，留空即不启用熔断切换，不影响启动。

补充：`tests/manual/llm_connectivity.py` 与 `sql_api_connectivity.py` 不读仓库根 `.env`，两脚本按 `Path(__file__).resolve().parent.parent / ".env"`（即 `tests/.env`）加载；所读 `INT_LLM_*` / `ZC_USER_INFO_API_URL` 的键名与缺失行为见上表，属外部依赖。`tests/.env` 由部署方提供，键名同主 `.env` 对应项；获取渠道 / 责任人：待部署方填写；缺失时两脚本读不到端点地址与凭据，连通性检查不通过（推断，属外部依赖）。


## 架构与工作流

### 分层与依赖

| 层 | 目录 | 职责 | 允许依赖 |
| --- | --- | --- | --- |
| 接入层 | `app/api` | 参数校验、状态构造、SSE 响应 | workflow / domain |
| 编排层 | `app/workflow` | 图装配、分支决策、节点横切逻辑 | services / core / domain |
| 业务层 | `app/services` | 检索、匹配、查询、生成等具体算法 | infrastructure / core / domain |
| Agent 能力域 | `app/agents` | `multi_api` 分支的 Executor Agent：提示词 / 中间件 / 工具 / 确定性分发 / 事件适配 / 取数门面 / 运行器 | core / domain / data_acquisition / infrastructure |
| 数据获取层 | `app/data_acquisition` | 两类取数实现：向量检索（metadata） / 甲方接口（zc / nk / GBase） | core / domain / infrastructure |
| 基础设施层 | `app/infrastructure` | Redis、MinIO、HTTP、文件与号码工具、`llm/` 大模型客户端 | core |
| 领域层 | `app/domain` | `GraphState`（状态定义）；检索协议模型归 `vector_retrieval/models.py` | 无 |
| 核心层 | `app/core` | 配置、外部上游默认值、日志、全链路 `request_id`、统一话术、事件形状、请求级任务槽 | 无 |

分层依赖方向：`api → workflow → services / agents / data_acquisition → infrastructure / domain → core`，
下层不反向依赖上层。`AppContext` 是唯一的装配点：各业务服务、两类取数客户端、
三个 LLM 主客户端（各可带一个备用客户端）、共享的 `LLMRateLimiter` / `ResponseCache` / `AgentGateway` / `ExecutorAgentRunner`、HTTP 客户端与 GBase 连接池在 `AppContext.__post_init__` 中集中构造，由 FastAPI `lifespan`
创建并挂到 `app.state`，关闭时统一释放；`RedisClient` / `MinioTools` / `NengkaiClient` / 共享 HTTP 连接池与 GBase 连接池同样全部在 `AppContext.__post_init__` 显式构造，不再有模块级全局单例。节点依赖由 `make_node(spec, ctx)`
闭包注入，事件恒定写入 custom stream。装配根 `AppContext` 位于 `app/bootstrap.py`（`app` 顶层，不在 `core`）：它认识各层实现并构造依赖，自身不参与业务逻辑；`core` 不再反向引用上层，运行时依赖方向严格单向。共享额度与缓存意味着切备用端点不会让配额翻倍，也不会重复缓存同一份结果。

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

SDK 自带重试由 `max_retries=0` 显式关闭，避免与本模块重试叠加上游压力；`max_retries` 只计首次失败后的传输层重试，`content_retries` 独立计内容级重试，退避为指数增长叠加随机抖动。`timeout` 作为整体请求超时下发给端点，`LLM_STREAM_READ_TIMEOUT` 约束流式单个 chunk 的等待上限。INT / ANS / EXEC 三个模型各装配一个 `LLMService` 实例，共用一份 `Settings.LLM_CALL` 策略与同一份共享 limiter / cache；启动预热也走 `invoke_text`，同样受策略与调用日志覆盖。EXEC 的 agent 链路不把 `LLMService` 当 model 传（其 `invoke_*` 会吞掉 `tool_calls`），而是用 `exec_llm.llm` 保留原生 `bind_tools`，再由 `app/agents/governance.py` 的 `GovernanceCallbackHandler` 在 callback 生命周期里复用同一份 limiter / breaker / cache 并重放同口径成功失败日志；熔断切换放节点层。流式失败日志中的「已生成内容」由客户端统一记录，`answer_generation` 的流式生成与失败上下文日志由客户端处理。`candidate_selection` 的局部 `Semaphore(8)` 作为单请求并发上限，与全局 RPM / TPM 配额形成两层防护。`GovernanceCallbackHandler` 另提供 `prune()` / `stats()`，并在 `finally` 中无条件回收临时条目，取消 / 重试 / 流式中断不会留下悬挂条目。

### 全链路请求标识

接入层中间件 `app/core/logging.py:log_requests` 为每个 HTTP 请求绑定 `request_id`（优先取上游 `X-Request-ID`，做白名单校验防日志注入），并回写同名响应头；`app/core/tracing.py` 用 `contextvars` 保证跨 async task / LangGraph 节点自动传递。`configure_logging()` 通过 loguru patcher 给每条日志注入 `{extra[request_id]}`；`make_node` 的 `messages` / `logs` 事件与 `answer_generation` 的 `answer_chunk` 事件也带同一 ID。业务函数无需显式传参，排查一次问答时可用响应头或任一条日志的 ID 串起全链路。

### 数据获取分层（两类取数模块）

项目的数据获取按来源拆成两个独立模块，均位于 `app/data_acquisition/`：

| 模块 | 来源 | 关键实现 | 模块级 README |
| --- | --- | --- | --- |
| `vector_retrieval/` | 部署的中间件进程查 Milvus，返回相似 QA 与 `metadata` | `RAGService`、`RetrievedAddService`、`metadata.py`、`keywords_client.py`、`models.py` | [metadata 字段清单与作用](app/data_acquisition/vector_retrieval/README.md) |
| `party_interfaces/` | 甲方查询接口：智策中枢 zc、能开 nk、GBase | `InfoQueryService`（编排）、`ZCClient`、`NKClient`、`QueryParameterBuilder`、`nengkai/`、`gbase.py` | [zc 参数与提取方式、nk 各业务入参](app/data_acquisition/party_interfaces/README.md) |

- zc 采用「全量提取参数、一次性下发、接收方自动过滤」；nk 每个业务维护专属入参和处理逻辑。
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
| `candidate_select` | 依次做检索结果补充（关键词 / access_key）、规则过滤、过滤规则筛选、LLM 择优（最多 5 个）；产出 `candidate_qa` / `final_answer` / `error`。召回（含每条成功补回的 `access_key` / `index` / `q` 与被去重排除的 q）、规则排除、择优丢弃/截断与选中理由逐条写成 `logs` 过程事件（`output`），不入 GraphState。 | `candidate_qa=[]`、`final_answer=OUT_OF_SCOPE`；错误前缀「候选选择失败」 |
| `get_similar_qa` | 把 `candidate_qa` 组装成 `SearchResultItem`，发 `get_similar_qa` 事件（`search_results`）；`/getSimilarQA` 从该事件取回 `results`。节点只回写 `error`。 | 无状态回滚；错误前缀「获取相似QA」 |
| `qa_match` | 用 LLM 从候选中择优，命中唯一项或走兜底匹配，并据 `metadata` 判断跳转 / 多接口 / 用户信息查询需求；产出 `matched_qa` / `needs_info_query` / `needs_redirection` / `redirection_uri` / `final_answer`。 | 复位 `needs_info_query` / `needs_redirection`，`final_answer=NO_MATCH`；错误前缀「QA匹配失败」 |
| `info_query` | 并发调用用户信息 / 能开接口，为 `matched_qa` 注入 `ref_info`，统一号码口径并写 Redis 历史映射；产出 `matched_qa` / `zc_query_parameter` / `nk_query_parameter` / `cached_phone` / `extracted_info` / `after_info_query`。 | `after_info_query=True`；错误前缀「UserInfo查询失败」 |
| `redirection` | 按 `redirection_uri` 发 `redirection` 事件（含 `access_key` / `cached_phone` / `session_id` / `redirection_uri`），并回写 `access_key` / `cached_phone`。 | `final_answer=OUT_OF_SCOPE` |
| `answer_generation` | 已有 `final_answer` 时直接推送；否则按匹配条目的 SOP 原文与 `ref_info` 调 `LLMService.invoke_stream` 流式生成，逐块发 `answer_chunk`，`api_code` 命中 `YESY_ZJYEBD` 或 `baoyuefei` 时另发 `formTable`；产出 `final_answer` / `access_key` / `attachment_exists`。 | `final_answer=OUT_OF_SCOPE` |
| `attachment_judge` | 据 `attachment_exists` 与最终回答判断是否展示附件：确定性检测答案末尾窗口内的「见附件」族引用（含变体白名单、末尾约束、紧邻否定词排除），不调用 LLM；发 `attachment_judge` 事件（`access_key` / `show_attachment`）；产出 `show_attachment`。 | `show_attachment=False` |
| `multi_api` | 在节点内直接跑 Executor Agent：由本轮 `retrieved_qa` / `matched_qa` 构造 `main_sop` / `sop_cache`，工具经 `AgentGateway` 复用 KQS 取数客户端，`EventAdapter` 翻译事件；可置 `needs_redirection` / `redirection_uri`；产出 `final_answer` / `needs_redirection` / `redirection_uri`。 | `final_answer=OUT_OF_SCOPE` |

节点表引用的兜底话术常量在 `app/core/messages.py` 单点定义：`OUT_OF_SCOPE` =「非常抱歉，这个问题超出了我目前的知识范围，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。」；`ATTACHMENT_FAILED` =「非常抱歉，附件内容提取失败，暂时无法为您提供准确解答。您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助！」；`NO_MATCH` =「对不起，未在数据库中找到相似内容，无法回答您的问题，抱歉」；`HISTORY_FAILED` =「快捷询问出现问题，您可以尝试换一种方式描述您的问题，或者联系[人工客服/相关部门]获取进一步帮助。」。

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

`make_node` 统一负责：`description` 非空时的 `messages` 事件（`node_state="processing"`）、计时、`node_durations`/`total_duration` 累计、
`logs` 事件、异常兜底与错误日志；上述事件写入 `get_stream_writer()`（custom stream），无运行模式分支。

### 扩展点

- **加节点**：写 handler → 加一条 `NodeSpec` → 在 `routing.py` 补边；无需新建文件。
- **换实现**：在 `AppContext.__post_init__` 替换服务构造，节点代码零改动；换 LLM 端点改 `INT_LLM_*` / `ANS_LLM_*`，配置备用端点改 `*_FALLBACK_*`，调整重试 / 超时 / 配额 / 缓存 / 熔断改 `Settings.LLM_CALL`，业务层不感知。
- **换附件提取上游**：`FileTools.load_files` 统一调用 `DOC2MD_URL`（doc2md-api 的 `POST /api/v1/convert`，multipart `file`，取响应 `markdown` 字段）；`xls` / `xlsx` 按当前口径跳过。
- **加结构化约束**：在 `invoke_json` 调用点传 `response_model` 或 `schema` 即可启用本地校验与内容级重试，无需改客户端。
- **换配置源**：修改 `Settings`（如接入配置中心），其余层不感知。
- **加外部服务**：通用连接在 `app/infrastructure` 增加客户端并纳入 `AppContext.aclose()`；向量检索 / 甲方查询接口分别在 `app/data_acquisition/vector_retrieval/`、`app/data_acquisition/party_interfaces/` 维护（见两个模块 README）。

## 设计与实现说明

`infrastructure/http.py` 提供进程内唯一共享连接池、按上游分类的 `TimeoutPolicies` 超时表与显式关闭入口；RAG、关键词召回、规则 spec 查询、智策中枢、接口扩展说明、历史会话日志、doc2md 附件转换与能开客户端全部经 `AppContext` 注入该池，单个服务不再自建客户端、也不得越权关闭全局池。`RedisClient` / `MinioTools` / `GBasePool` 同样由 `AppContext` 显式构造并纳入 `aclose()`；GBase 池设 `pool_recycle` 主动回收老化连接，关键词表、知识 ID 映射与接口编码扩展说明各带进程内 TTL 缓存（只缓存成功结果）。

主链路的并发与调用数口径：RAG 两路检索并发执行；关键词命中后的各 `get_ids` 查询以 `Semaphore(8)` 限流并发、按原顺序汇总，保证补回顺序不变；`qa_match` 采用两阶段判定，仅当未唯一确定时才发起第二次 LLM；`FileTools.load_files` 用每请求独立暂存目录 + `Semaphore(4)` 并发处理附件，并设整批总超时。规则 spec 查询与上述三处 TTL 缓存均带失效兜底，上游一次故障不会被缓存成长期空数据。

GBase 池的 `connect()` 幂等且并发安全，`probe()` 必要时先惰性建连再借还连接执行 `SELECT 1`，供 `/ready` 探活；`FileTools.load_files` 的整批总超时为 `BATCH_TIMEOUT_SECONDS=600` 秒。关键词 / 规则 / 接口说明的 TTL 缓存为进程内生效，多实例部署时各实例独立；强制刷新可重启实例或调用各模块 `clear_cache()`。

代码内常量口径（无对应环境变量，取值在源码中固定）：`app/core/defaults.py` 的 `MINIO_BUCKET="xagent"`；`app/data_acquisition/party_interfaces/gbase.py` 的 `POOL_RECYCLE_SECONDS=1800`、`POOL_MINSIZE=1`、`POOL_MAXSIZE=10`；`app/data_acquisition/vector_retrieval/retrieved_add.py` 的 `MAX_CONCURRENT_KEYWORD_LOOKUPS=8`；`app/infrastructure/file_tools.py` 的 `MAX_CONCURRENT_ATTACHMENTS=4`；`app/core/log_context.py` 的 `MAX_LOG_CONTEXT_CHARS=2000`。

### 内部改造边界与约定

本仓库的**上下游契约面**由 `app/api/`、`app/domain/state.py`、`app/workflow/nodes.py` / `routing.py`、`app/agents/event_adapter.py`、`.env` / `.env.example`（77 键集合与 `SELF_HOST` 注入）、`Dockerfile` / `run.sh`、`pyproject.toml` 与两份锁文件承载；对 RAG / 智策 / 能开 / GBase / MinIO / doc2md 的请求体与解析口径同样冻结。纯内部改造只调整「状态怎么传、依赖怎么装、冗余怎么清」，不改变 HTTP 路径、SSE `type` 集合及字段形状、`[DONE]` / `X-Request-ID` / `current_node`、`.env` 77 键集合与镜像 / 启动脚本口径。唯一例外：清理未使用的直接依赖时同步重生成 `pyproject.toml` 与两份锁文件，但保持其余包精确版本零漂移。

当前生效的内部约定：

- **状态显式写回**：`retrieved_add.add_retrieved_with_reasons` 返回补回后的新列表、不原地 `append` 入参；`candidate_select` 把该结果显式放进 patch 的 `retrieved_qa`。不依赖「状态里的列表恰好是同一个对象」的可变副作用，LangGraph 做快照 / checkpoint 时语义一致。该字段不在本节点 emit 白名单内，`logs` 事件形状不变。
- **调用策略唯一对象**：`Settings.LLM_CALL` 直接构造 `infrastructure/llm/config.py` 的 `LLMCallConfig`（含 `rate_limit_max_wait`），`AppContext._llm()` 以 `config=call_cfg` 注入，不再逐字段手工搬运；INT / ANS / EXEC 三个 `LLMService` 共用同一份策略实例。
- **治理回调归位**：EXEC 组的 `GovernanceCallbackHandler` 在 `app/agents/governance.py`，与 agent 同域，core 不反向依赖 infrastructure。
- **共享工具的位置**：`app/agents/_json.py` 的 `maybe_json` 是 `dispatch` 与 `middleware` 的唯一实现。放在 agents 包下而非 `tools` 包下，是为了避免 `tools/__init__` 重导出 → `get_knowledge` → `dispatch` 的运行时循环导入；新增共享模块时应沿用这一层位原则。
- **常量与缓存口径**：固定知识 ID 集中在 `app/resources/spec_ids.py`（不新增环境变量键）；`api_code_extend` 与 `keywords_client` 一致，只缓存成功且非空的返回值。`.idea/` 随 tarball 存在，由 `.gitignore` 排除版本控制。

`node_durations` 无上限与 `GovernanceCallbackHandler.prune()` 被现有测试断言为既有约定，均保留；两个「包级循环依赖」经复核是 `__init__` 重导出造成的分析口径伪环，非运行时循环依赖。以下项会踩到契约线，需单独评审后再动，当前保持原状：索引口径统一（涉及 `candidate_qa` 字段与 `/getSimilarQA` 结果）、`multi_api` 双编排合并、治理状态外部化支持多副本、拆镜像构建目标与 `.env` 键集合。

### 整改记录（结构 / 冲突 / 长跑能力）

本轮整改以「**不动 `/ask` 的 SSE 契约**」为前提，包体取自 codeload 的 master tarball（解压后 151 个文件），未使用网页快照或推测补全。冻结项：`/ask` 与 `/getSimilarQA` 的请求字段、SSE 事件类型集合与各事件键 / 字段插入顺序、`data: [DONE]`、`X-Request-ID`、14 个 `NodeSpec` 的 emit 白名单、9 条条件边 / 5 条静态边、`GraphState` 33 键、`.env` 77 键集合与 `SELF_HOST` 注入口径、两份锁文件，以及 `run.sh` 的 `docker run` 启动参数。契约金标准测试与原始包逐字节比对均确认未动。

**P0 · 冲突纠错**

- 未知能开接口不再静默成功（`nk.py`）：原返回 `success=True` + 空 `data`，agent 会拿空数据继续生成答案；改为 `success=False` 并带明确错误串。
- 流式配额等待失败的熔断成对记账（`infrastructure/llm/client.py`）：`check()` 已占半开名额，而 `limiter.acquire()` 抛错不在原 `except BaseException` 覆盖内，会泄漏名额、主端无法自愈；现单独 `record_failure()` 后上抛，与 `GovernanceCallbackHandler.on_llm_start` 一致。
- 时间预取槽改用共享可变容器（`core/tasks.py`）：原 `_var.set(task)` 只写入 LangGraph 子任务的 context 副本，`info_query` 读不到，预取白做最后被取消；现与 `_tasks` 同策略存可变 dict。
- `NodeSpec` 一致性断言（`workflow/tracking.py`、`nodes.py`）：`__post_init__` 校验 `on_error ⊆ emit`；删除 `REDIRECTION` 的 `on_error={"final_answer": OUT_OF_SCOPE}` 死配置（该节点后直接 END 且字段不在 emit 内），`make_node` 仍统一记 `error`。
- `final_answer` 三态归一（`domain/state.py`、`workflow/routing.py`）：新增 `has_final_answer()` / `final_answer_text()`，`None` / `""` / 纯空白统一视为无答案；路由中 `is not None` 与 truthy 混用全部替换。

**P1 · 收敛冗余与工程规范**

- 通用 TTL+LRU 缓存（新增 `infrastructure/ttl_cache.py`）：`api_code_extend`、`keywords_client`、`rule_match` 三处自管的 `dict + monotonic + asyncio.Lock` 统一为 `TTLCache`，用 `MISSING` 哨兵区分「未命中」与合法空值，缓存键仍带 url、仍只缓存成功且非空结果、单飞语义保留；`zc.py` 用 Redis 跨实例缓存，语义不同未并入。
- SSE 事件形状集中构造（`core/stream_events.py` 及 9 个调用点）：9 个事件工厂逐字复刻原字典的键与插入顺序，调用点仍传自己的 `get_stream_writer()`；`EventAdapter` 继续独占 `multi_api` 分支翻译，`skip_connection` 的历史日志回放保持原样。
- 旧层标注现代化与规则集对齐：自动修复 235 项（PEP 585 标注、import 排序、`zip(strict=)` 等）；`E501` 显式列入 `pyproject.toml` 的 `ignore` 并注明理由（提示词 / 话术 / 契约文本按业务语义保持单行，折行会把换行带进模型或前端文本），`B904` 补 `from exc`；验收命令改为与声明规则集一致的 `ruff check .`。
- CI 落地（新增 `.github/workflows/ci.yml`）：按 dev 锁 `--require-hashes` 安装 → `compileall` → `check_lock.py` → `ruff check .` → `pytest -q`。

**P2 · 长久高效运行**

- `/ask` 端到端上限、并发上限、显式递归上限（`api/routes.py`、`core/defaults.py`）：`ASK_TIMEOUT_SECONDS=600` 在「等待下一个事件」的间隙判定，到点正常发 `[DONE]` 收尾、不抛异常、不引入跨 `yield` 的取消，15 秒心跳不变；`MAX_CONCURRENT_REQUESTS=32` 为等待式信号量（按 event loop 惰性重建，超限排队不拒绝），覆盖 `/ask` 与 `/getSimilarQA`；`WORKFLOW_RECURSION_LIMIT=40` 经 `astream(config=...)` 显式下发。三者都是代码内常量，不占 `.env` 的 77 键集合。
- 启动期降级快照可自愈（`bootstrap.py`、`api/routes.py`）：`startup_degraded` 由 `list[str]` 改为 `dict[str, float]`（label → 时间戳）；`/ready` 在 `STARTUP_DEGRADED_TTL_SECONDS=300` 到期后按标签做一次短超时（`STARTUP_REPROBE_TIMEOUT_SECONDS=5`）重探，成功即清除、失败刷新时间戳，不每次 `/ready` 都打上游。
- 时间口径收口（新增 `core/clock.py`）：7 处 `datetime.now()` 统一为 `clock.now()`，行为与原先完全一致（naive datetime，容器本地时区），时间基准只剩一处。
- `RUN_MODE` 默认 PROD（`core/settings.py`）：原默认 `TEST` 会给 Executor 系统提示追加调试语句；非 PROD 仍只发 `RuntimeWarning` 不阻断。

**经复核保持原状的项（不盲目改）**

- **HEALTHCHECK 仍轮询 `/health`**：改成 `/ready` 会让一次上游抖动把容器标记 unhealthy，违背「上游抖动不应触发容器重启」的设计；就绪由编排系统读 `/ready` 控制流量接入。
- **镜像构建 / 挂载策略**：由部署方拍板「以整目录挂载、`--user` 覆盖为准」收口，见上文「镜像与源码脱钩」；`Dockerfile` 只装运行时 + 依赖，`/app` 为空挂载点，`run.sh` 的 `docker run` 参数一行未动，`tests/test_deployment_mount_contract.py` 锁住该口径。
- **limiter / breaker 状态仍为进程内**：这是「多副本」的前提条件而非本次整改项，外置需共享存储与一致性设计。

**部署侧需要知道的变化**

1. 单次 `/ask` 超 600 秒正常以 `[DONE]` 收尾；同时在途请求超 32 会排队而不是被拒绝。两个值在 `app/core/defaults.py`，按机器规格调整。
2. 启动期 LLM 预热失败的降级标签最长 300 秒后自动重探恢复，无需重启实例清除。
3. 换环境若不显式设置 `RUN_MODE`，默认即为 `PROD`（不再带调试提示）。
4. 镜像只装运行时与依赖，`app/` 源码、`.env`、`logs/` 必须随 `-v <项目根>:/app` 提供；不带挂载启动会 fail fast，进程身份只由 `--user` 决定。

## 验证

```bash
python -m compileall -q app tests scripts          # 全量语法检查
python scripts/check_lock.py                      # 依赖声明与锁一致性
pytest -q                                        # 254 个纯逻辑单元测试（含整改回归）
ruff check .                                     # 与 pyproject.toml 声明的规则集一致
curl -s http://127.0.0.1:23333/ready                # 就绪探针验收
```

判定标准：`pytest -q` 以 `254 passed` / `13 subtests passed` 结束；`ruff check .` 以 `All checks passed!` 结束；
`python scripts/check_lock.py` 输出「锁文件校验通过」；`compileall` 静默且退出码为 0 即通过。`RUN_MODE` 默认改为 PROD 后，测试套不再产生 `RuntimeWarning`。CI 以 `.github/workflows/ci.yml` 执行同一组命令。
新增整改回归共 15 条（`test_refactor_p0.py` 5 条、`test_refactor_p2.py` 6 条、`test_deployment_mount_contract.py` 4 条），加上原有 239 条共 254 条；契约金标准 `tests/test_l2_contract_golden.py` 与 `tests/test_resilience_refactor.py` 原样通过，可确认 `/ask` 的 SSE 契约未被改动。
这些检查不依赖外部服务（锁校验纯离线，安装环节按锁中的 sha256 校验）；`tests/test_llm_infrastructure.py` 用假 LLM 覆盖配额、缓存、熔断、备用端点、结构化校验与内容级重试，`tests/test_resilience_refactor.py` 覆盖请求级任务回收、SSE 心跳、就绪探针、超时策略、限流最大等待、日志截断与治理状态清理，`tests/test_internal_refactor.py` 覆盖显式状态写回、策略对象唯一、共享工具与常量、失败值不缓存等内部约定，`tests/test_refactor_p0.py` / `tests/test_refactor_p2.py` 覆盖本次整改的冲突纠错与长跑约束，`tests/test_deployment_mount_contract.py` 锁住「整目录挂载 + --user 覆盖」的部署形态，`tests/manual/` 下的脚本需在上游全部可达后手动执行。

`tests/manual/` 脚本的执行命令与可判定成功信号（成功信号取自脚本 stdout 打印）：

- `python tests/manual/llm_connectivity.py`：出现 `✅ LLM 调用成功！` 视为连通。
- `python tests/manual/sql_api_connectivity.py --api-code <api_code> --phone <phone> [--region-num <region_num>]`：出现 `✅ 用户信息服务调用成功！` 视为连通；`<api_code>` / `<phone>` / `<region_num>` 由部署方提供（属外部依赖）。
- `python tests/manual/ask_smoke.py`：出现 `✅ 流结束` 视为流完整结束。
- `python tests/manual/get_similar_qa_smoke.py`：出现 `✅ 响应状态码: 200` 视为连通。
- `python tests/manual/rule_match_smoke.py`：stdout 出现 `匹配到的索引: [...]` 视为执行完成。
- `tests/manual/look_data.py`：只定义 `retrieved_qa` / `candidate_qa` 样例数据，无 `main` 入口，不单独执行。
- `python tests/manual/ask_agent_smoke.py --url http://127.0.0.1:23333/ask`：出现 `✅ 收到 [DONE]` 视为流完整结束且事件类型未越出契约（需上游可达）。

## 多接口分支：Executor Agent

### 融合边界

本进程在 `multi_api` 节点内直接运行 Executor Agent，**对外契约冻结**：`/ask` / `/getSimilarQA` / `/health`
的请求字段、SSE 事件类型集合（`messages` / `logs` / `answer_chunk` / `attachment_judge` /
`redirection` / `formTable`）、`[DONE]` 结束标记、`X-Request-ID`、`current_node=multi_api`
均未变化，前端零改动。`/ready` 是只读运维探针，不参与上述业务契约；其响应体新增
`startup.degraded` 字段（启动期预热降级快照），监控 / 编排系统按需读取，业务调用方无需改动。

替换只在 `is_multi_api=True` 分支生效：`qa_match` 或 `stuff_matched_qa` 依据
`app/data_acquisition/vector_retrieval/metadata.py` 的「多接口」键置位；`info_query`
遇到 `接口-多接口` 短路为 `"多接口类型"`、不实调接口，因此**不会重复查智策/能开**。

### 节点内链路

```
multi_api 节点
 ├─ main_sop / sop_cache ← 本轮 retrieved_qa / matched_qa
 ├─ create_agent(model=exec_llm.llm, tools=TOOLS, middleware=[ExecutorMiddleware])
 │    ├─ get_knowledge     按 ID 取动态 SOP；action: call_tool 确定性执行
 │    ├─ get_zhice_info    智策中枢（复用 ZCClient 的 Redis 缓存 + 入参归一化）
 │    ├─ get_nengkai_info  能开余额 / 包月费（复用 NKClient + GBase subsid）
 │    └─ invoke_agent      aafter_model 拦截 → redirection + jump_to: end
 ├─ GovernanceCallbackHandler 复用同一份 limiter / breaker / cache / request_id 日志
 └─ EventAdapter 把 (mode, chunk) 翻成冻结的 /ask 事件
```

| 文件 | 职责 |
| --- | --- |
| `app/agents/event_adapter.py` | **唯一**事件翻译点：`messages` / `warning` / `error` → `answer_chunk`；`logs` / `tool_monitor` / `redirection` → `logs`；`formTable` 直发；`redirection` 白名单「账单 / 流量 / 家庭宽带 / 余额溯源」映射 `redirection_uri` 后 break |
| `app/agents/runner.py` | 构造 agent 输入、`astream(["messages","custom"])`；不引入第二张编译子图；备用端点 agent 启动预编译，熔断时节点层二选一 |
| `app/agents/dispatch.py` | `action: call_tool` 的确定性执行，结果并入 `tool_result`；`tool_parameters` 支持单 dict 或 list；每次实调发 `tool_monitor` |
| `app/agents/gateway.py` | 工具访问 KQS 既有 `RAGService` / `ZCClient` / `NKClient` 的门面，不新建 httpx 客户端与 GBase 连接池 |
| `app/agents/governance.py` | EXEC 组治理回调：`on_llm_start` 熔断检查 + 配额预扣，`on_llm_end` 按真实 usage 结算 + 成功日志，`on_llm_error` 全额退还 + 失败上下文日志（不含 api_key） |
| `app/domain/zhice_params.py` | 智策入参归一化 / 请求体构造 / 余额趋势图，零依赖纯函数 |
| `app/domain/rule_conditions.py` | 「关键匹配 / 停止匹配」条件规则解析的唯一实现，零依赖纯函数，A 侧规则过滤与 agent 侧知识条件共用 |

能开 HTTP 客户端在
`app/data_acquisition/party_interfaces/nengkai/client.py`：共享 `AppContext.http`、
凭据来自 `Settings`、token 按 `client_id` 缓存、余额与包月费对称重试 `MAX_ATTEMPTS` 次；
`nengkai/balance.py` / `baoyuefei.py` 提供薄适配与展示转换函数。

### 行为差异（部署前需回归）

1. `multi_api` 分支在本进程内运行 Executor Agent，不经过独立 HTTP 服务。
2. `get_knowledge` 返回的 `action: call_tool` 由代码确定性执行，模型不再自行决定接口调用；
   `tool_result` 形状与 `tool_monitor` 事件形状保持不变。
3. `main_sop` 直接取自本轮检索结果，少一次按 ID 取 SOP 请求；查其它 `access_key`
   仍走 `QUERY_KNOWLEDGE_BY_IDS_URL`。
4. EXEC 组模型调用与 INT / ANS 同源覆盖配额、熔断、缓存实例、token 结算与日志；
   `LLM_MAX_RETRIES` 统一按 KQS 口径（=2）。
5. 运行模式：新增 `RUN_MODE`，`TEST` 会给 Executor 系统提示追加工具调用分析语句；
   生产必须 `PROD`，`Settings.validate()` 在非 PROD 时发 `RuntimeWarning`。
6. 依赖为 LangChain / LangGraph 1.x（`create_agent` / `AgentMiddleware` 所需），
   实际版本由锁文件固定。

### 凭据与时区

`EXEC_LLM_API_KEY` 与 `NK_*_CLIENT_SECRET` 在随包 `.env` / `.env.example` 中为占位值
`replace-me`，部署时注入轮换后的真实值并清理 Git 历史。时间口径并入容器本地时区
（`Dockerfile` 固定 `TZ=Asia/Shanghai`），与 `parameters.py` /
`answer_generation.py` 口径一致；`settings.py` 仍不提供 TZ 应用配置项。

