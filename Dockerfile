# syntax=docker/dockerfile:1
# 小信知识问答系统 · v2（LLM 全量基础能力版）· 运行时 + 依赖载体镜像
# 部署口径（唯一）：整目录挂载 + --user 覆盖。
#   镜像只提供 Python 3.12 运行时、时区、按锁安装的依赖层与健康检查；
#   实际运行的 app/ 源码、.env、logs/ 全部由 `docker run -v <项目根>:/app` 提供，
#   进程身份全部由 `--user "$(id -u):$(id -g)"` 提供。镜像内 /app 是**空挂载点**，
#   不携带源码、凭据、日志目录，也不创建应用用户；不带 -v 直接跑会因找不到 app 包
#   而启动失败（fail fast），这是预期行为，不是自包含镜像。
# 基础镜像取 3.12：pyproject.toml 的 requires-python = ">=3.11" 无上界，3.12 满足；
# 且与主交付归档 L1 的 Python 3.12.12 运行时、L2 的 python3.12/site-packages 同大版本，
# 与离线归档态（3.12）同大版本，避免两套解释器口径分裂。
# requirements.lock.txt 由 ./scripts/relock.sh 按 --python-version 3.12 解析，
# 与本镜像解释器口径一致。
#

FROM python:3.12-slim

LABEL org.opencontainers.image.title="xiaoxin-kqs" \
      org.opencontainers.image.version="2.0.0" \
      org.opencontainers.image.description="智能知识问答系统（FastAPI + LangGraph）· 运行时依赖载体（源码由 -v 挂载）" \
      org.opencontainers.image.source="https://github.com/yangyu00/xiaoxin_KQS" \
      xiaoxin.kqs.image-role="runtime-deps"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Shanghai

# 项目时间口径依赖容器本地时区（README「时间口径」）：镜像内固定时区，
# 避免不同宿主机 TZ 漂移导致 parse_time_range / compute_cycle 结果不一致。
# 主交付镜像的 TZ 由 config.Env 提供，时区数据由 L1 提供，口径一致；run.sh 不注入 -e TZ。
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
 && echo "${TZ}" > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

# app/core/settings.py 以 Path(__file__).resolve().parents[2] 定位 BASE_DIR，
# 故工作目录必须是仓库根（运行时由挂载卷填充）；PYTHONPATH=/app 让 app 包可直接 import。
# 主交付镜像 config.WorkingDir 同为 /app。这里不创建 /app 下任何文件：
# 任何写入都会在 `-v <项目根>:/app` 后被遮蔽，且会掩盖「宿主机目录必须完整」的约束。
WORKDIR /app

# 依赖层：锁文件复制到镜像自有路径（不放 /app，避免被挂载卷遮蔽语义混淆），
# 依赖不变时复用缓存，不必重跑 pip。requirements.lock.txt 由 ./scripts/relock.sh
# 生成（--python-version 3.12），固定全部传递依赖的精确版本与 sha256 hash；
# --require-hashes 让 pip 拒绝任何未锁定 / 被篡改的包。pyproject.toml 仅作为声明源
# 与元数据，构建期不再从它动态解析依赖（tomllib 动态读清单的在线 pip 路径已废弃）。
# 注意这是「联网按锁安装」路径：FROM 在线拉取、pip 按锁从 index 下载 wheel；
# 离线环境请改用主交付归档，其 L2 已离线展开 78 个 wheel。
COPY requirements.lock.txt /opt/kqs/requirements.lock.txt
RUN python -m pip install --no-cache-dir --require-hashes -r /opt/kqs/requirements.lock.txt

# 不设 USER：镜像内没有应用用户、没有 chown，容器默认 root，
# 由 run.sh 的 --user "$(id -u):$(id -g)" 覆盖为宿主机运行者；
# 挂载卷内源码 / .env / logs 的属主本来就是该运行者，天然可写。
# loguru 写 /app/logs/app.log，logs/ 由 run.sh 启动前以运行者身份 mkdir -p 创建。
# 依赖装在 /usr/local/lib/python3.12/site-packages，对非 root 用户全局可读。

# API_PORT / API_HOST 默认值来自 app/core/settings.py
# 主交付镜像 config.ExposedPorts 同为 23333/tcp；run.sh 映射 -p ${PORT}:23333。
EXPOSE 23333

# GET /health 返回 {"status":"healthy","service":"knowledge-qa-system"}
# 主交付镜像 config.Healthcheck 与本行逐字一致；
# run.sh 的 STARTUP_CHECK_SECONDS 默认 120s，与 start-period 20s + interval 30s × retries 3
# = 110s 的判定口径对齐，避免脚本先于 HEALTHCHECK 误报启动失败。
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3)" || exit 1

# 用 python -m uvicorn 而非 console script，避免 PATH 差异；app/main.py 暴露模块级 app，
# 由挂载卷提供。主交付镜像 config.Cmd 与本行一致，另有
# Entrypoint=["/bin/sh","/usr/local/bin/docker-entrypoint.sh","api"]
# 在 exec 本 Cmd 前完成 mkdir -p /app/logs 与分支回显；本镜像不含该脚本，不设 ENTRYPOINT
# （镜像内 /app 为空，日志目录由宿主机挂载卷提供）。
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "23333"]

# 构建与运行（必须带整目录挂载，否则 import 失败）：
#   ./scripts/relock.sh       # 仅当 pyproject.toml 依赖声明有改动时执行
#   docker build -t xiaoxin-kqs:src .
#   ./run.sh build            # 等价于上面一行 + 用 xiaoxin-kqs:src 启动
# 主交付镜像（离线，本次部署默认路径，外部归档由部署方提供）：
#   docker load -i xiaoxin-kqs-v2.tar
#   ./run.sh                  # 或 ./run.sh load，使用 xiaoxin-kqs:v2，不要执行 build
# 两个 tag 的启动参数完全相同（--user / --security-opt / -v / -p / -e SELF_HOST /
# --restart unless-stopped），仅镜像 tag 不同；镜像内即便自带源码（主交付归档 L3）
# 也会被 -v 遮蔽，一律以宿主机项目目录为准：
#   docker run -dit --name xiaoxin_kqs -p 23333:23333 \
#     --user "$(id -u):$(id -g)" --security-opt seccomp=unconfined \
#     -v "$(pwd):/app" -e "SELF_HOST=<部署机IP>" --restart unless-stopped <镜像tag>
# 配置注入（不 COPY .env；由 run.sh 把整个项目挂到 /app）：
# .env 随项目挂载进入容器；已注入的环境变量优先（load_dotenv override=False），也可用 --env-file。
# 构建上下文由 .dockerignore 收窄为仅 requirements.lock.txt，凭据与源码不进入 daemon。
