# 小新知识问答系统（重构版）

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
├── docs/                        # 架构说明、重构对照、迁移清单
├── pyproject.toml
├── .env                         # 随包交付，原仓库真实值 + 回填参数，可直接运行
└── .env.example                 # 字段模板，用于换环境时对照
```

分层依赖方向：`api → workflow → services → infrastructure / domain → core`，
下层不反向依赖上层。`tests/manual/` 由 pytest 的 `norecursedirs` 排除，
不会被误收集去连真实服务。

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
  运行参数。重构后代码不再内嵌这些值，因此这一步是**启动必需**，
  `Settings.validate()` 实测 0 缺项。
- `.idea/` 不再进入仓库；`.env.example` 作为换环境时的字段模板保留。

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

## 验证

```bash
python -m compileall -q app tests                 # 全量语法检查
pytest -q                                        # 50 个纯逻辑单元测试
ruff check . --select F                          # 错误级静态检查
ruff check app/core app/domain app/workflow app/api app/main.py --select E,F
```

判定标准：`pytest -q` 以 `50 passed` 结束；`ruff check` 以 `All checks passed!` 结束；
`compileall` 静默且退出码为 0 即通过。这三项不依赖外部服务；`tests/manual/` 下的脚本
需在上游全部可达后手动执行。

以上四项在交付前均已实际跑通；`tests/manual/` 下的脚本需先启动外部服务再手动执行。

详细的设计与逐项改动见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与
[`docs/REFACTORING.md`](docs/REFACTORING.md)。
