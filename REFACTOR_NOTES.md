# xiaoxin_KQS 稳定性改造说明

本轮改造针对运行稳定性、资源生命周期与主链路耗时，不改变 `/ask`、`/getSimilarQA`、`/health` 的对外契约。

## 一、依赖装配与连接池

- `app/infrastructure/http.py` 提供**进程内唯一共享 httpx 连接池**、按上游分类的 `TimeoutPolicies` 超时表与显式关闭入口；池被外部关闭后可自动重建。
- 原先各自建客户端的 RAG、关键词召回、规则 spec 查询、智策中枢、接口编码扩展说明、历史会话日志、doc2md 附件转换、能开客户端，全部改为由 `AppContext` 显式注入该池；单个服务不再越权关闭全局池。
- `RedisClient`、`MinioTools`、`GBasePool`、`NengkaiClient` 取消模块级全局单例，统一在 `AppContext.__post_init__` 构造并纳入 `aclose()`；`nengkai/` 下的薄适配函数改为接收客户端参数。
- GBase 池增设 `pool_recycle=1800` 主动回收老化连接，并补 `probe()` 探活；MinIO 下载改走线程池，避免阻塞事件循环。

## 二、请求级收尾

- 新增 `app/core/tasks.py`：以 contextvars 持有**可变任务集合**，LangGraph 子任务里登记的后台任务仍能被 HTTP 层看到并回收。
- `preprocess_query` 的时间解析预取改用 `spawn()` 登记；`/ask` 与 `/getSimilarQA` 在 `finally` 中统一取消并读取异常，客户端断连不留悬挂协程。
- `/ask` 生成器加了心跳（默认 15 秒一行 `: keep-alive` SSE 注释）与 `finally` 清理：取消在途取数、关闭工作流流、回收本请求后台任务。注释行不进 `data:` 通道。
- `InfoQueryService` 的并发接口查询增加 `finally` 取消保护。

## 三、调用数与延迟

- RAG 两路检索改为并发执行。
- 关键词命中后的多个 `get_ids` 查询以 `Semaphore(8)` 限流并发、按原顺序汇总，补回顺序与串行版一致。
- `qa_match` 由「唯一匹配 + 兜底择优投机并行」改为**两阶段判定**，仅未唯一确定时才发起第二次 LLM，减少 unique 路径白发调用。
- `FileTools.load_files` 改为每请求独立暂存目录（文件名带 request_id + 序号，消除并发覆盖）、`Semaphore(4)` 并发、整批 600 秒总超时；`xlsx` 跳过口径不变。
- 关键词表、知识 ID 映射、接口编码扩展说明、规则 spec 查询各带进程内 TTL 缓存（300 秒，**只缓存成功结果**），上游一次故障不会被缓存成长期空数据。

## 四、可观测与防护

- 新增 `GET /ready` 就绪探针：短超时探测 GBase / Redis，并暴露限流器、agent 治理回调、LLM 缓存的进程内状态；依赖不可达返回 503，但**不代表进程该重启**。`/health` 保持纯存活语义，仍是容器 HEALTHCHECK 目标。
- `LLMRateLimiter` 增加 `LLM_RATE_LIMIT_MAX_WAIT`（默认 60 秒）：配额排队超限抛 `TimeoutError` 走原有兜底，不无限挂起。
- `GovernanceCallbackHandler` 增加 TTL 清理 `prune()`、`stats()` 与 `finally` 无条件回收，避免取消 / 重试 / 流式中断留下悬挂条目。
- 新增 `app/core/log_context.py`：失败日志中的 prompt / 原始返回 / 已生成内容统一保留首尾、截断中段（2000 字符）；文件 sink 默认 `INFO` 级，可通过 `configure_logging(file_level=...)` 调为 DEBUG。

## 五、配置与文档

- 新增 1 个配置键 `LLM_RATE_LIMIT_MAX_WAIT=60`，`.env` 与 `.env.example` 同步为 **77 个键**，键集合一致。
- `README.md`、`DOCKER.md`、`how_to_run` 同步接口表、探针语义、并发口径、键数、测试数量与验证标准。
- 新增 `tests/test_resilience_refactor.py`（17 项），覆盖任务回收、SSE 心跳、就绪探针、超时策略、限流最大等待、日志截断与治理状态清理。

## 六、验证结果

| 检查 | 结果 |
| --- | --- |
| `python -m compileall -q app tests` | 静默通过 |
| `ruff check . --select F` | All checks passed! |
| `ruff check app/core app/domain app/workflow app/api app/main.py --select E,F` | All checks passed! |
| `pytest -q` | **206 passed**, 13 subtests passed |

以上均不依赖外部服务；`tests/manual/` 下的连通性脚本仍需上游全部可达后手动执行。

## 七、部署注意

1. 新增 `/ready` 是另加的只读运维探针，不参与冻结的业务契约，可用它控制流量接入。
2. 若反向代理此前按 idle timeout 掐断 SSE，可依 `HEARTBEAT_INTERVAL_SECONDS` 调整心跳间隔。
3. 关键词 / 规则 / 接口说明的 TTL 缓存为进程内生效，多实例部署时各实例独立；如需强制刷新，重启实例或调用各模块 `clear_cache()`。
4. 共享连接池、Redis / MinIO / GBase / 能开客户端的生命周期完全由 `AppContext` 管理，新增外部服务时按同一方式接入 `aclose()`。
