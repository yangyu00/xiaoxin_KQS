# Docker 构建与镜像分发

## 交付物

| 文件 | 作用 |
| --- | --- |
| `xiaoxin-kqs-v2.tar` | 本仓库不含该归档；由使用者手动执行 `docker load -i <归档>` 导入，`run.sh` 直接用已有镜像启动 |
| `Dockerfile` | 生产镜像定义：`python:3.11-slim` + 依赖层缓存 + 非 root + 时区 + 健康检查 |
| `.dockerignore` | 把 `.env`、密钥、测试、缓存、镜像包排除在构建上下文之外 |
| `run.sh` | 唯一的一键脚本：`start` / `build` / `health` / `logs` / `stop`；固定带 `--user`、`seccomp=unconfined`、整个项目挂载，并自动注入 `SELF_HOST` |
| `how_to_run` | 极简中文运行说明：工作流、镜像与启动命令、接口、文件职责、字段、排障 |

## 使用外部镜像归档或自行构建

镜像标签：`xiaoxin-kqs:v2`（`run.sh` 的 `IMAGE_TAG` 默认值）。

本仓库不含 `xiaoxin-kqs-v2.tar`；镜像由使用者手动导入，例如：

```bash
docker load -i xiaoxin-kqs-v2.tar
docker images | grep xiaoxin-kqs

docker run -dit --name xiaoxin_kqs -p 23333:23333 \
  --user "$(id -u):$(id -g)" \
  --security-opt seccomp=unconfined \
  -v "$(pwd):/app" \
  -e "SELF_HOST=$(hostname -I | cut -d' ' -f1)" \
  --restart unless-stopped \
  xiaoxin-kqs:v2

curl -s http://127.0.0.1:23333/health
# {"status":"healthy","service":"knowledge-qa-system"}
```

可用 `IMAGE_TAG` / `CONTAINER` / `PORT` / `NO_HEALTH` 覆盖 `./run.sh` 的默认参数。


脚本固定加三条运行约束，手动启动上面那条命令也照此执行：

| 约束 | 参数 | 目的 |
| --- | --- | --- |
| 权限一致 | `--user "$(id -u):$(id -g)"` | 容器内进程 uid/gid 等于执行 `run.sh` 的宿主机用户；整个项目挂载后文件属主本来就是运行者，两者一致 |
| 关闭 seccomp | `--security-opt seccomp=unconfined` | 按部署要求关闭 seccomp 过滤 |
| 整个项目挂载 | `-v "$(pwd):/app"`（可写） | 源码、`logs/`、`.env` 随项目一起进容器，不再单独挂 `.env:ro`；改源码或配置后重启容器即生效 |

`run.sh` 启动前会校验项目目录完整（含 `.env`），并以运行者身份 `mkdir -p logs`，
供 loguru 写 `/app/logs/app.log`。`docker exec` 做健康检查时也显式带同一 `--user`。

本仓库不含预置镜像归档；如需从源码构建，执行 `./run.sh build`（等价于「自行构建」一节的 `docker build`），也可用 `docker save -o xiaoxin-kqs-v2.tar xiaoxin-kqs:v2` 导出归档。
## 镜像设计要点

1. **依赖层缓存**：先只 `COPY pyproject.toml README.md`，用 Python 3.11 内置 `tomllib` 读取 `[project].dependencies` 交给 pip，再 `COPY app/`。业务代码改动不会触发依赖重装；新增依赖无需改 Dockerfile。
2. **单份源码**：设 `PYTHONPATH=/app`，`app/` 直接可 import，不做 `pip install .` 二次安装；`CMD` 用 `python -m uvicorn` 而非 console script，避免 PATH 差异。
3. **非 root**：镜像内创建系统用户 `app` 并 `USER app`；`/app/logs` 归其所有，因为 `configure_logging()` 默认写 `logs/app.log`。**但** `run.sh` 启动时用 `--user` 覆盖为运行者 uid/gid，且整个项目挂载到 `/app`，此时 `/app/logs` 属主由宿主机目录决定（启动前已 `mkdir -p` 保证可写）。
4. **时区固定**：`TZ=Asia/Shanghai` + 安装 `tzdata`。项目的 `parse_time_range` / `compute_cycle` / `answer_generation` 使用无时区的 `datetime.now()`，容器与宿主机时区不一致会改变业务时间口径。
5. **构建期自检**：`compileall -q app` 做语法检查，随后清掉 `__pycache__`；不 import `app.main`，避免构建期触发日志落盘。
6. **凭据不进镜像**：`.env` 随整个项目在运行时可写挂载；`load_dotenv(..., override=False)` 保证已注入的环境变量优先，也支持 `--env-file`。
7. **本机地址不进配置**：`.env.example` 里 9 处本机地址统一为 `${SELF_HOST}`（原 `MULTIAPI_SERVICE_URL` 一处随独立服务融合下线已删除）；`run.sh` 探测部署机 IP 后以 `-e SELF_HOST` 注入，换服务器无需改 `.env`。未注入时启动期报错。

## 自行构建（有 Docker 的机器）

不依赖额外脚本，三条标准命令即可：

```bash
# 1. 构建
docker build -t xiaoxin-kqs:v2 .

# 2. 启动（也可直接 ./run.sh build 一步完成上面两步）
docker run -dit --name xiaoxin_kqs -p 23333:23333 \
  --user "$(id -u):$(id -g)" \
  --security-opt seccomp=unconfined \
  -v "$(pwd):/app" \
  -e "SELF_HOST=$(hostname -I | cut -d' ' -f1)" \
  --restart unless-stopped xiaoxin-kqs:v2

# 3. 需要离线分发时再导出
docker save -o xiaoxin-kqs-v2.tar xiaoxin-kqs:v2
```

目标机器 `docker load -i xiaoxin-kqs-v2.tar` 即可；也可用
`docker save xiaoxin-kqs:v2 | gzip > xiaoxin-kqs-v2.tar.gz` 压缩外层
（`docker load` 会自动识别 gzip 流）。**注意**：内部 `<layer>/layer.tar` 必须是
未压缩 tar，不能单独 gzip 它，否则 `diffID` 校验会失败。

需要交叉构建时给 `docker build` 加 `--platform linux/amd64`；想换标签就改
`IMAGE_TAG` 环境变量（`./run.sh build` 支持）或直接改 `-t` 参数。

## 运行期约定

- `GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`，镜像内置 HEALTHCHECK 轮询该端点；另可用 `GET /ready` 探测 GBase / Redis 实际连通性（异常为 503，不代表进程该重启）。`/ask` 在节点间无事件时每 15 秒发一行 `: keep-alive` SSE 注释。
- 启动期 `AppContext.startup()` 会建 GBase 连接池并按 `WARMUP_ON_STARTUP` 预热三个 LLM 端点（含 EXEC_LLM）；`Settings.validate()` 缺配置会阻断启动。Redis / MinIO / RAG / 各 `*_URL` 在请求期按需访问。
- LLM 策略键（`LLM_RPM`、`LLM_TPM`、`LLM_RATE_LIMIT_MAX_WAIT`、`LLM_CACHE_*`、`LLM_CB_*`、`*_FALLBACK_*` 等）均有代码默认值，未显式配置也能启动；`LLM_RPM=0` / `LLM_TPM=0` 表示不限流，`LLM_RATE_LIMIT_MAX_WAIT` 限制配额排队上限，备用端点三项齐全才启用熔断切换。全部配置项共 77 个键（含 SELF_HOST；74 项必用 + 3 项 EXEC 备用端点），键名与本地占位值见 `.env.example`。
- 排障：响应头 `X-Request-ID`、SSE 事件与所有 loguru 日志携带同一个 `request_id`。
- 容器进程 uid/gid 与执行 `run.sh` 的用户一致（`--user`），不会退回镜像里的 `app(1000)`；整个项目可写挂载到 `/app`，改源码或 `.env` 后 `./run.sh stop && ./run.sh` 重启即生效。
- 若容器启动报缺少配置，检查项目根目录 `.env` 是否存在（`BASE_DIR` 由 `settings.py` 的 `parents[2]` 定位，工作目录必须是 `/app`；整个项目挂载后就是 `/app/.env`）。
- `SELF_HOST` 由 `run.sh` 自动探测并注入（优先级：显式环境变量 > `.env` 中填值 > 自动探测）；手动 `docker run` 必须自行加 `-e SELF_HOST=<部署机IP>`，否则 `Settings.validate()` 会阻断启动。上游服务需监听 `0.0.0.0` 或该 IP，容器经宿主机网络访问。
