# 纯内部改造说明

本批次只调整**状态怎么传、依赖怎么装、冗余怎么清、文档怎么写**，不动任何上下游契约面：

- HTTP 路径、请求/响应模型、SSE 事件 `type` 集合及字段形状、`[DONE]` / `X-Request-ID` / `current_node` 全部不变；
- `.env` / `.env.example` 的 77 键集合与 `SELF_HOST` 注入机制不变；
- 对 RAG / 智策 / 能开 / GBase / MinIO / doc2md 等外部上游的请求体与解析口径不变；
- `run.sh` 子命令、默认 tag、`docker run` 参数、`Dockerfile` 的 HEALTHCHECK / CMD、`pyproject.toml` 与两份锁文件不变。

## 改动清单

| # | 改动 | 文件 |
|---|---|---|
| 1 | `add_retrieved_with_reasons` 不再原地 `append` 传入的 `retrieved_qa`，改为返回副本；`candidate_select` 显式把补回结果写进 patch。消除「靠状态列表对象可变性传值」的语义隐患，LangGraph 做快照 / checkpoint 时结果一致 | `retrieved_add.py`、`workflow/handlers.py` |
| 2 | 合并重复的 `LLMCallSettings` / `LLMCallConfig`：`Settings.LLM_CALL` 直接构造 `LLMCallConfig`，`AppContext._llm()` 删掉 18 行手工搬运、改为 `config=call_cfg`；`rate_limit_max_wait` 补进唯一策略对象 | `core/settings.py`、`core/context.py`、`infrastructure/llm/config.py` |
| 3 | 重复的 `_maybe_json` 收敛到 `app/agents/_json.py`（放在 agents 包下而非 tools 包下，避免触发 `tools/__init__` 的重导出形成运行时循环） | `agents/_json.py`（新）、`agents/dispatch.py`、`agents/middleware.py` |
| 4 | `core/llm_governance.py` 下沉为 `agents/governance.py`，消除 core 反向依赖 infrastructure 的分层倒置；同步更新 3 个测试的 import 与 patch 路径、README 与包说明 | `agents/governance.py`（新）、`core/context.py`、`tests/*`、`README.md`、`agents/__init__.py` |
| 5 | `api_code_extend` 不把失败 / 空返回写进 TTL 缓存，与 `keywords_client` 的「只缓存成功且非空」口径对齐 | `party_interfaces/api_code_extend.py` |
| 6 | 固定知识 ID 移到 `app/resources/spec_ids.py`，服务层引用常量；不新增环境变量键 | `resources/spec_ids.py`（新）、`services/rule_match.py` |
| 7 | 删除随包的 `.idea/` 9 个 IDE 文件；同步 `.gitignore` 注释、README 事实描述、`.dockerignore` 的 `how_to_run.txt` 文件名 | `.idea/`、`.gitignore`、`.dockerignore`、`README.md` |
| 8 | 新增 5 个回归测试覆盖上述改动（入参不被修改、patch 显式携带 `retrieved_qa`、策略对象唯一、工具与常量共享、空值不缓存） | `tests/test_internal_refactor.py`（新） |

## 明确未纳入本批次

- **索引口径统一、`/ask` 端到端超时与背压、时间口径去 `datetime.now()`、删 aiohttp 兼容路径、拆镜像构建目标**：属于会踩契约线的边界项，需单独评审。
- **SSE `logs` 形状统一、`multi_api` 双编排合并、`/ready` 改实时探测、治理状态外部化、`.env` 键集合变更**：属于契约变更，未动。
- **拆两个「包级循环依赖」**：复核后确认是「`__init__` 重导出 + 子模块兄弟导入」在分析口径上形成的伪环，非运行时循环依赖，不做无意义改动。（实施过程中曾因把共享模块放进 `tools` 包而真实触发过一次，已通过调整模块位置解决。）
- **删除 `select_candidates` / `rule_match` / `add_retrieved` 三个薄包装**：均被 `tests/` 的 legacy 契约测试引用，保留。
- **`node_durations` 次数上限、`GovernanceCallbackHandler.prune` 定时化**：被 `test_workflow.py` / `test_resilience_refactor.py` 断言为既有内部约定，本批次不动。
- **`estimate_tokens` / `usage_of` 与客户端同名实现归一**：两边输入对象类型不同（LLMResult vs AIMessage），强行合并会动日志口径。

## 验证结果

```
python -m compileall -q app tests scripts      → 退出码 0
python -m ruff check . --select F               → All checks passed!
python -m ruff check <改动文件> --select I        → All checks passed!
python scripts/check_lock.py                    → 锁文件校验通过（生产 73 / 开发 78 包）
python -m pytest -q                             → 222 passed, 13 subtests passed
```

唯一的 warning 是既有测试 `test_settings.py::test_missing_secrets_are_reported_never_defaulted`
中 `RUN_MODE=TEST` 触发的 `RuntimeWarning`，与本次改动无关。
