# 重构对照报告

## 0. 数据来源与取数校验

本次重构只基于按顺序命中的仓库包体，不使用网页快照、记忆或推测补全内容：

| 顺序 | URL | HTTP | gzip | 解压后文件 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 1 | `codeload.github.com/yangyu00/xiaoxin_KQS/tar.gz/refs/heads/master` | 200 | 合法 | 78 个 | **命中，停止** |
| 2 | `legacy.tar.gz/master` | — | — | — | 未尝试 |

包体解压共 78 个文件（68 个 `.py`、6382 行 Python 代码、`.idea/` 10 个 XML、
`.env` 等）。业务实现逐文件迁移到新结构，未丢弃任何算法，也未凭空补写业务逻辑。

## 1. 原项目的主要坏味道

| # | 问题 | 规模 |
| --- | --- | --- |
| 1 | `app/core/dependencies.py` 里 18 个模块级全局单例，节点反向 import | 15 个文件依赖 |
| 2 | 每个节点一个文件，15 份相同的 import / 装饰器 / `try-except` / 兜底文案 | 16 个节点文件 |
| 3 | `graph.py` 内嵌 9 个路由函数 + 9 段 `add_conditional_edges`，其中 `stuff_matched_qa` 与 `qa_match` 判断逐字重复 | 275 行 |
| 4 | `/ask` 与 `/getSimilarQA` 各手写一份 30 字段初始状态，且都漏 `history_id` / `minimal_question` / `access_key` | 2 处，潜在 `KeyError` |
| 5 | 同一句兜底话术散落 13 处，还带 1~3 个感叹号差异 | 15 次字面量 |
| 6 | 配置类用类属性 `os.getenv`，MinIO 密钥带明文默认值；`gbase.py` 内嵌两套数据库 IP / 账号 / 密码 | 30 个文件引用 config |
| 7 | 数据模型散在 `rag_service.py` 与全项目无引用的 `models/schemas.py` | 死代码 |
| 8 | `.idea/` 直接入库；无 `pyproject.toml`、无根 `.gitignore`，配置未按领域分组 | 工程化缺失 |
| 9 | `tracked_node` 用 A~Z 后缀记录重复节点，硬编码最多 26 次；异常路径下 `result` 可能未定义 | 装饰器 |
| 10 | 命名不统一：`multiAPI_service.py`、`my_test_unit/`、`*_service.py` 后缀冗余 | 全项目 |

## 2. 逐项改动

### 结构分层

```
app/core/config.py + dependencies.py + llm_clients.py
        → core/settings.py + core/context.py + core/logging.py + core/messages.py
app/models/schemas.py（死代码）+ rag_service.py 内的模型
        → domain/models.py
app/workflow/state.py → domain/state.py（新增 initial_state 工厂）
app/workflow/nodes/*.py（15 个）
        → workflow/handlers.py（15 个纯函数）+ workflow/nodes.py（1 张规格表）
app/utils/tracked_node.py → workflow/tracking.py
app/utils/** → app/infrastructure/**（含命名规整）
app/core/general_knowledge.py → app/resources/general_knowledge.py
my_test_unit/** → tests/**（纯单元测试）+ tests/manual/**（需外部服务的手动脚本）
.idea/ → 删除；.env → 保留并补齐 13 个键；新增 .env.example / .gitignore / pyproject.toml
```

完整的文件级搬迁清单见 [`MIGRATION_MAP.txt`](MIGRATION_MAP.txt)。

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

## 3. 配置回填（运行必需）

原项目把一部分连接参数写死在代码里。重构后 `settings.py` 是唯一读取点，这些值
必须从环境传入，否则 `validate()` 会在启动阶段阻断。因此 `.env` 在原仓库
32 个键的基础上补齐 13 个键：

| 来源 | 回填的键 | 说明 |
| --- | --- | --- |
| `gbase.py` 的 `AsyncGbaseDB2` | `GBASE_HOST/PORT/USER/PASSWORD/DB` | 原 main 通过 `get_asyncDB2("opera")` 使用；备用库参数以注释留在 `.env` 末尾 |
| `config.py` 的默认值 | `VLM2MD_URL` / `FILE2MD_URL` | 两个文档解析服务地址 |
| `config.py` 的默认值 | `API_HOST` / `API_PORT` / `CONFIDENCE_THRESHOLD` / `INT_LLM_TEMPERATURE` / `ANS_LLM_TEMPERATURE` | 原先靠代码兜底，现显式化 |
| 新增开关 | `WARMUP_ON_STARTUP=true` | 等价于原 lifespan 固定执行的 LLM 预热 |

- 原 `.env` 的 32 个键值**一字未改**；含 `#` 等特殊字符的值已正确加引号，
  `dotenv` 实测可完整解析，共 45 个键。
- 原 `.env` 中 `PROD_USER_INFO_API_URL` / `BILL_USER_INFO_API_URL` 本就为空，
  原样保留并在文件内加注释标出原代码默认值，便于按需填写。
- `tests/test_messages.py` 的回归断言只约束 `app/**/*.py`，确保连接参数不再
  回到源码；`.env` 作为配置文件不受该断言约束。

## 4. 等价性与边界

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

## 5. 验证结果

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

量化：文件 78 → 73（含随包 `.env`），Python 文件 68 → 65，节点文件 16 → 0，
`config` 引用 30 → 0，业务代码中的兜底文案字面量 15 → 0（仅 4 个常量定义处），
ruff F 级问题 22 → 0。总行数 6382 → 6470：业务实现零删减，减少的是重复样板，
新增的是分层骨架、50 个单元测试与文档。

## 6. 后续建议（按收益排序）

1. 为 18 个服务的纯函数（规则匹配、号码处理、参数拼装）补契约测试，
   把长函数 `info_query.py`（655 行）、`skip_connection.py`（511 行）按
   「编排 / 请求 / 解析」拆分。
2. 收编剩余的自建 HTTP 客户端，统一超时与重试策略。
3. 引入 CI：`ruff check` + `pytest` + `compileall`，避免 `.idea/` 与缓存文件再次入库。
4. 补上两个原为空的用户信息端点，跑一次真实 HTTP 端到端冒烟。
