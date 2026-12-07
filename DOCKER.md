# Docker 构建与镜像分发

## 交付物

| 文件 | 作用 |
| --- | --- |
| `../xiaoxin-kqs-v2.tar` | **随交付提供**的可直接 `docker load -i` 的镜像归档（148 MiB，标准 `docker save` 格式） |
| `Dockerfile` | 生产镜像定义：`python:3.11-slim` + 依赖层缓存 + 非 root + 时区 + 健康检查 |
| `.dockerignore` | 把 `.env`、密钥、测试、缓存、镜像包排除在构建上下文之外 |
| `run.sh` | 唯一的一键脚本：`load` / `build` / `health` / `logs` / `stop`；固定带 `--user`、`seccomp=unconfined`、整个项目挂载 |
| `how_to_run` | 极简中文运行说明：工作流、镜像与启动命令、接口、文件职责、字段、排障 |

## 直接使用预置 tar 包

镜像标签：`xiaoxin-kqs:v2`，架构 `linux/amd64`。

```bash
docker load -i ../xiaoxin-kqs-v2.tar
docker images | grep xiaoxin-kqs

docker run -dit --name xiaoxin_qa -p 23333:23333 \
  --user "$(id -u):$(id -g)" \
  --security-opt seccomp=unconfined \
  -v "$(pwd):/app" \
  --restart unless-stopped \
  xiaoxin-kqs:v2

curl -s http://127.0.0.1:23333/health
# {"status":"healthy","service":"knowledge-qa-system"}
```

更省事的做法是在本目录执行 `./run.sh`：它会自动在本级 / 上级 / 上两级目录找
`xiaoxin-kqs-v2.tar`，`docker load` 后以 `-dit` 启动容器并轮询 `/health`。
可用 `IMAGE_TAG` / `CONTAINER` / `PORT` / `IMAGE_TAR` / `NO_HEALTH` 覆盖。

脚本固定加三条运行约束，手动启动上面那条命令也照此执行：

| 约束 | 参数 | 目的 |
| --- | --- | --- |
| 权限一致 | `--user "$(id -u):$(id -g)"` | 容器内进程 uid/gid 等于执行 `run.sh` 的宿主机用户；整个项目挂载后文件属主本来就是运行者，两者一致 |
| 关闭 seccomp | `--security-opt seccomp=unconfined` | 按部署要求关闭 seccomp 过滤 |
| 整个项目挂载 | `-v "$(pwd):/app"`（可写） | 源码、`logs/`、`.env` 随项目一起进容器，不再单独挂 `.env:ro`；改源码或配置后重启容器即生效 |

`run.sh` 启动前会校验项目目录完整（含 `.env`），并以运行者身份 `mkdir -p logs`，
供 loguru 写 `/app/logs/app.log`。`docker exec` 做健康检查时也显式带同一 `--user`。

归档结构（Docker v1.10+ `docker save` 兼容格式）：

```
manifest.json
<config-hash>.json
<layer-id>/VERSION        # 1.0
<layer-id>/json           # legacy layer 元数据
<layer-id>/layer.tar      # 未压缩 tar，diffID = sha256(该文件)
```

已校验：`RepoTags` 含 `xiaoxin-kqs:v2`、`config.rootfs.diff_ids` 与 layer.tar 的
sha256 一致、镜像 `User=app` / `WorkingDir=/app` / `Cmd` 为 uvicorn、
`EXPOSE 23333`、HEALTHCHECK 轮询 `/health`、`/tmp` 为 `01777`、
`/app/app` 属 `app(uid 1000)`、66 个业务 `.py` 与交付源码逐文件哈希一致、
无 `.env` / `.pyc` / 私钥进入镜像。

> **这份 tar 不是 `docker build` 的产物**：构建环境没有 Docker daemon /
> daemon socket、无提权能力，且基础镜像仓库不可达，因此按标准 `docker save`
> 归档规范离线组装了等价 rootfs。差异如下，评估是否用于生产时请留意：
>
> | 项 | 预置离线 tar | `Dockerfile` 构建产物 |
> | --- | --- | --- |
> | 基础 | Python 3.12 最小 rootfs + 系统动态库 | 官方 `python:3.11-slim` + `tzdata` |
> | 依赖 | pip wheels 直接落地到 `site-packages` | `pip install` 同一份 `[project].dependencies` |
> | shell / 包管理 | `dash`，无 apt / dpkg | Debian slim 自带 apt |
> | 时区 | `Asia/Shanghai` zoneinfo 文件 + `TZ` 环境变量 | 安装 `tzdata` 并设 `TZ` |
> | 层 | 单 layer | 依赖层 + 源码层 |
>
> 两者都满足 `requires-python >= 3.11`，运行行为（FastAPI + LangGraph + v2 LLM
> 能力域）一致。若需要严格按 `Dockerfile` 从官方基础镜像重建，在任意有 Docker
> 的机器上执行 `./run.sh build` 即可（等价于下面的 `docker build`）。

## 镜像设计要点（相对仓库原 Dockerfile 的变化）

1. **依赖层缓存**：先只 `COPY pyproject.toml README.md`，用 Python 3.11 内置 `tomllib` 读取 `[project].dependencies` 交给 pip，再 `COPY app/`。业务代码改动不会触发依赖重装；新增依赖（含 v2 的 `jsonschema>=4.20`）无需改 Dockerfile。
2. **单份源码**：设 `PYTHONPATH=/app`，`app/` 直接可 import，不再 `pip install .` 把包复制进 site-packages；`CMD` 用 `python -m uvicorn` 而非 console script，避免 PATH 差异。
3. **非 root**：镜像内创建系统用户 `app` 并 `USER app`；`/app/logs` 归其所有，因为 `configure_logging()` 默认写 `logs/app.log`。**但** `run.sh` 启动时用 `--user` 覆盖为运行者 uid/gid，且整个项目挂载到 `/app`，此时 `/app/logs` 属主由宿主机目录决定（启动前已 `mkdir -p` 保证可写）。
4. **时区固定**：`TZ=Asia/Shanghai` + 安装 `tzdata`。项目的 `parse_time_range` / `compute_cycle` / `answer_generation` 使用无时区的 `datetime.now()`，容器与宿主机时区不一致会改变业务时间口径。
5. **构建期自检**：`compileall -q app` 做语法检查，随后清掉 `__pycache__`；不 import `app.main`，避免构建期触发日志落盘。
6. **凭据不进镜像**：与仓库原有约定一致，`.env` 随整个项目在运行时挂载（可写，不再是 `:ro` 单独挂载）；`load_dotenv(..., override=False)` 保证已注入的环境变量优先，也支持 `--env-file`。

## 自行构建（有 Docker 的机器）

不依赖额外脚本，三条标准命令即可：

```bash
# 1. 构建
docker build -t xiaoxin-kqs:v2 .

# 2. 启动（也可直接 ./run.sh build 一步完成上面两步）
docker run -dit --name xiaoxin_qa -p 23333:23333 \
  --user "$(id -u):$(id -g)" \
  --security-opt seccomp=unconfined \
  -v "$(pwd):/app" \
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

- `GET /health` 返回 `{"status":"healthy","service":"knowledge-qa-system"}`，镜像内置 HEALTHCHECK 轮询该端点。
- 启动期 `AppContext.startup()` 会建 GBase 连接池并按 `WARMUP_ON_STARTUP` 预热两个 LLM 端点；`Settings.validate()` 缺配置会阻断启动。Redis / MinIO / RAG / 各 `*_URL` 在请求期按需访问。
- 新增的 LLM 策略键（`LLM_RPM`、`LLM_TPM`、`LLM_CACHE_*`、`LLM_CB_*`、`*_FALLBACK_*` 等，共 61 个配置键）全部有代码默认值，未显式配置也能启动；`LLM_RPM=0` / `LLM_TPM=0` 表示不限流，备用端点三项齐全才启用熔断切换。完整键名见 `.env.example`。
- 排障：响应头 `X-Request-ID`、SSE 事件与所有 loguru 日志携带同一个 `request_id`。
- 容器进程 uid/gid 与执行 `run.sh` 的用户一致（`--user`），不会退回镜像里的 `app(1000)`；整个项目可写挂载到 `/app`，改源码或 `.env` 后 `./run.sh stop && ./run.sh` 重启即生效。
- 若容器启动报缺少配置，检查项目根目录 `.env` 是否存在（`BASE_DIR` 由 `settings.py` 的 `parents[2]` 定位，工作目录必须是 `/app`；整个项目挂载后就是 `/app/.env`）。
