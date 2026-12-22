# 编排接入示例（单实例约束 + 就绪探针）

本目录只提供**接入范例**，不参与镜像构建（`.dockerignore` 白名单只有 `Dockerfile`
与 `requirements.lock.txt`），也不被 `pytest` 收集。`README.md` 仍是项目唯一的部署
与架构口径来源，这里只补两件原先缺的闭环：单实例约束、探针指向。

## 1. 单实例是硬约束

`_REQUEST_SLOTS`、`LLMRateLimiter`、`ResponseCache`、各端点 `CircuitBreaker` /
`CallGovernor`、`startup_degraded` 与共享 httpx / GBase / Redis / MinIO 客户端都是
**进程内对象**。因此：

- 只允许 `uvicorn app.main:app` 单进程；不要加 `--workers`，不要设置
  `WEB_CONCURRENCY` / `UVICORN_WORKERS`；
- 编排层副本数固定为 1（compose `deploy.replicas: 1`，K8s `replicas: 1`）；
- 需要水平扩展时，先把进程内配额 / 熔断 / 降级快照外置（如 Redis 分布式限流与
  共享熔断状态），再调整副本数，不能只改副本数。

多实例下会出现的症状：RPM/TPM 实际额度按实例数翻倍、同一端点熔断状态分裂、
`/ready` 各实例结论不一致、启动期降级快照只在其中一个实例自愈。

## 2. 探针闭环

| 探针 | 路径 | 含义 |
| --- | --- | --- |
| liveness | `/health` | 只表示进程存活，不探测外部依赖；镜像内置 HEALTHCHECK 也用它 |
| readiness | `/ready` | GBase / Redis 实时 probe + 启动期降级快照 + 治理状态；未就绪返回 503 |

`Dockerfile` 的 HEALTHCHECK 固定探 `/health`，**不会**把上游不可达的实例摘出流量。
必须把编排系统的 readinessProbe 指向 `/ready`，否则上游持续抖动时实例会一直接
失败请求。`/ready` 的响应里：

- `checks.gbase` / `checks.redis`：实时探测；GBase 惰性重连成功后自动恢复；
- `startup.degraded`：启动期 LLM 预热失败标签，TTL 到期后由 `/ready` 轻量重探自愈；
- `llm_governance.<端点>.stale`：该端点治理状态机里超期未成对的票据数。

治理票据**不做 TTL 自动结算**（长流式可能超过 `ENTRY_TTL_SECONDS` 后正常收尾，
自动按失败结算会误记熔断失败）。`stale` 只作观测；确认异常后由运维显式调用
`GET /ready?settle_stale=1`（内部转 `AppContext.settle_stale_governors()`）回收，
响应多带一个 `stale_settled` 计数；不带该参数时 `/ready` 无副作用、响应形状不变。

注意 `/ready` 不探 RAG、MinIO、doc2md 等每请求必需的上游，名为 ready 实为**部分
就绪**：这些上游的可达性仍需靠调用侧超时、熔断与日志告警覆盖。

## 3. 使用示例

- `compose.example.yaml`：在**项目根目录**执行
  `SELF_HOST=<部署机IP> HOST_UID="$(id -u)" HOST_GID="$(id -g)" docker compose -f deploy/compose.example.yaml up -d`
  （卷路径按 compose 文件所在目录解析，`../:/app` 指向项目根）；
  若复制成项目根的 `compose.yaml`，把卷路径从 `../:/app` 改成 `.:/app`。
- 固定约束与 `run.sh` 一致：`--user "$(id -u):$(id -g)"`（compose 用 `user`）、
  `seccomp=unconfined`、整个项目目录挂 `/app`、`SELF_HOST` 注入部署机 IP、
  `--restart unless-stopped`。

Kubernetes 片段（同样单副本）：

```yaml
replicas: 1
livenessProbe:
  httpGet: { path: /health, port: 23333 }
  periodSeconds: 30
readinessProbe:
  httpGet: { path: /ready, port: 23333 }
  periodSeconds: 10
  failureThreshold: 3
```
