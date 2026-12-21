# 整改记录（结构 / 冲突 / 长跑能力）

本轮按「**不动 `/ask` 的 SSE 契约**」前提推进 P0 → P2 整改。包体取自
`https://codeload.github.com/yangyu00/xiaoxin_KQS/tar.gz/refs/heads/master`
（HTTP 200 / gzip 校验通过 / 解压后 151 个文件），未使用网页快照或推测补全。

冻结项（全程未改）：`/ask` 与 `/getSimilarQA` 的请求字段、SSE 事件类型集合、
各事件的键与字段插入顺序、`data: [DONE]` 结束标记、`X-Request-ID`、
`NODE_SPECS` 的 14 个节点与 `emit` 白名单、9 条条件边 / 5 条静态边、
`GraphState` 33 键、`.env` / `.env.example` 的 77 键集合与 `SELF_HOST` 注入口径、
`Dockerfile` / `run.sh` 的部署形态、两份锁文件。

---

## P0 · 冲突纠错与隐式契约显式化

| 改动 | 文件 | 说明 |
| --- | --- | --- |
| 未知能开接口不再静默成功 | `app/data_acquisition/party_interfaces/nk.py` | 未知 `api_name` 原返回 `success=True` + 空 `data`，agent 会拿空数据继续生成答案；改为 `success=False` 并带明确错误串。 |
| 流式配额等待失败的熔断成对记账 | `app/infrastructure/llm/client.py` | `invoke_stream` 中 `check()` 已占用半开名额，而 `limiter.acquire()` 抛错时不在原 `except BaseException` 覆盖范围内，导致名额泄漏、主端点无法自愈。现在单独 `record_failure()` 后上抛，与 `GovernanceCallbackHandler.on_llm_start` 口径一致。 |
| 时间预取槽改用共享可变容器 | `app/core/tasks.py` | `_time_info` 原用 `_var.set(task)` 替换值，写入只留在 LangGraph 子任务的 context 副本里，`info_query` 读不到，预取白做最后被取消。现与 `_tasks` 一样存可变 dict，子节点写入对父 / 兄弟节点可见。 |
| `NodeSpec` 一致性断言 | `app/workflow/tracking.py`、`app/workflow/nodes.py` | `__post_init__` 校验 `on_error ⊆ emit`；删除 `REDIRECTION` 的 `on_error={"final_answer": OUT_OF_SCOPE}` 死配置（该节点后直接 END 且字段不在 emit 内，兜底文本既不下发也无消费者）。`make_node` 仍统一记 `error`。 |
| `final_answer` 三态归一 | `app/domain/state.py`、`app/workflow/routing.py` | 新增 `has_final_answer()` / `final_answer_text()`，`None` / `""` / 纯空白统一视为无答案；路由中 `is not None` 与 truthy 的混用全部替换，与 `answer_generation` 已有的 truthy 口径对齐。 |

## P1 · 收敛冗余与工程规范

| 改动 | 文件 | 说明 |
| --- | --- | --- |
| 通用 TTL+LRU 缓存 | 新增 `app/infrastructure/ttl_cache.py` | `api_code_extend`、`keywords_client`、`rule_match` 三处自管的 `dict + monotonic + asyncio.Lock` 统一为 `TTLCache`；用 `MISSING` 哨兵区分「未命中」与合法的空值，缓存键仍带 url / 仍只缓存成功且非空的结果，单飞（singleflight）语义保留。`zc.py` 用的是 Redis 跨实例缓存，语义不同，未并入。 |
| SSE 事件形状集中构造 | `app/core/stream_events.py` 及 9 个调用点 | 新增 `answer_chunk_event` / `logs_content_event` / `tool_monitor_event` / `form_table_event` / `warning_event` / `tool_redirection_event` / `service_redirection_event` / `get_similar_qa_event` / `attachment_judge_event`，逐字复刻原字典的键与插入顺序；各调用点仍传自己的 `get_stream_writer()`。`EventAdapter` 继续独占 `multi_api` 分支翻译；`skip_connection` 的 `writer(entry)` 是历史日志回放，不是构造新事件，保持原样。 |
| 旧层标注现代化 + 规则集对齐 | 全仓 `ruff check . --fix --unsafe-fixes` | 自动修复 235 项（PEP 585 标注、import 排序、`zip(strict=)` 等）；`E501` 显式列入 `pyproject.toml` 的 `ignore` 并注明理由（提示词 / 话术 / 契约文本按业务语义保持单行，折行会把换行带进模型或前端文本），`B904` 补 `from exc`。验收命令由缩窄的 `--select F` / 指定目录改为 `ruff check .`，与声明规则集一致。 |
| CI 落地 | 新增 `.github/workflows/ci.yml` | 承接 `pyproject.toml` 注释中的「CI 会校验两者一致」：按 dev 锁 `--require-hashes` 安装 → `compileall` → `check_lock.py` → `ruff check .` → `pytest -q`。 |

## P2 · 长久高效运行

| 改动 | 文件 | 说明 |
| --- | --- | --- |
| `/ask` 端到端上限、并发上限、显式递归上限 | `app/api/routes.py`、`app/core/defaults.py` | `ASK_TIMEOUT_SECONDS=600`：在「等待下一个事件」的间隙判定，到点正常发 `[DONE]` 收尾，不抛异常、不引入跨 `yield` 的取消，15 秒心跳行为不变；`MAX_CONCURRENT_REQUESTS=32` 为等待式信号量（按 event loop 惰性重建，超限排队不拒绝），覆盖 `/ask` 与 `/getSimilarQA`；`WORKFLOW_RECURSION_LIMIT=40` 经 `astream(config=...)` 显式下发。三者都是代码内常量，不占 `.env` 的 77 键集合。 |
| 启动期降级快照可自愈 | `app/bootstrap.py`、`app/api/routes.py` | `startup_degraded` 由 `list[str]` 改为 `dict[str, float]`（label → 时间戳）。`/ready` 在 `STARTUP_DEGRADED_TTL_SECONDS=300` 到期后按标签做一次短超时（`STARTUP_REPROBE_TIMEOUT_SECONDS=5`）重探，成功即清除、失败刷新时间戳；不每次 `/ready` 都打上游，慢上游也拖不住健康检查。老装配对象若为 list 形态仍按列表返回。 |
| 时间口径收口 | 新增 `app/core/clock.py` | 7 处 `datetime.now()` 统一为 `clock.now()`；行为与原先完全一致（naive datetime，容器本地时区），但时间基准只剩一处，未来改 UTC / 注入假时钟无需逐文件找。 |
| `RUN_MODE` 默认 PROD | `app/core/settings.py`、`README.md` | 原默认 `TEST` 会给 Executor 系统提示追加调试语句；改为默认 `PROD`，非 PROD 仍只发 `RuntimeWarning` 不阻断。测试套不再产生 warning。 |

### 经复核保持原状的项（不盲目改）

- **HEALTHCHECK 仍轮询 `/health`**：改成 `/ready` 会让一次上游抖动把容器标记 unhealthy，违背仓库「上游抖动不应触发容器重启」的设计；两者口径不同是有意的，不是缺陷。就绪由编排系统读 `/ready` 控制流量接入。
- **镜像构建 / 挂载策略不改**：`Dockerfile`（镜像内源码、`USER app`、`chown`）与 `run.sh`（整目录挂载、`--user` 覆盖）互为遮蔽，且默认部署态依赖仓库外 `xiaoxin-kqs:v2` 归档。二选一需要部署方决策与配套交付流程，不属于可在仓库内闭环的改动。
- **limiter / breaker 状态仍为进程内**：这是「多副本」的前提条件而非本次整改项；外置需要 Redis 等共享存储与一致性设计，改完才谈横向扩容。
- **索引口径统一、`multi_api` 双编排合并、治理状态外部化、拆镜像构建目标**：README 已列为需单独评审的契约面，未动。

## 验证结果

```
python -m compileall -q app tests scripts   # 通过
python scripts/check_lock.py               # 锁文件校验通过：生产 66 包 / 开发 71 包
python -m ruff check .                     # All checks passed!
python -m pytest -q                        # 250 passed, 13 subtests passed
```

新增回归：`tests/test_refactor_p0.py`（5 条）、`tests/test_refactor_p2.py`（6 条），
加上原有 239 条共 250 条纯逻辑测试。其中契约金标准
`tests/test_l2_contract_golden.py`（`emit` 白名单、SSE 事件形状、77 键集合、
三类 stats 键集合）与 `tests/test_resilience_refactor.py`（心跳、断连清理、
`/ready` 形状）全部原样通过，可确认 `/ask` 的 SSE 契约未被改动。

## 部署侧需要知道的变化

1. 单次 `/ask` 超过 600 秒会正常以 `[DONE]` 收尾；同时在途请求超过 32 会排队而不是被拒绝。两个值在 `app/core/defaults.py`，按实际机器规格调整。
2. 启动期 LLM 预热失败的降级标签最长 300 秒后会自动重探恢复，无需再靠重启实例清除。
3. 换环境若不显式设置 `RUN_MODE`，默认即为 `PROD`（不再带调试提示）。
