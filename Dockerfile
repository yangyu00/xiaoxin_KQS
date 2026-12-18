# syntax=docker/dockerfile:1
# 小信知识问答系统 · v2（LLM 全量基础能力版）· 源码重建用 Dockerfile
# 基础镜像取 3.12：pyproject.toml 的 requires-python = ">=3.11" 无上界，3.12 满足；
# 且与主交付归档 L1 的 Python 3.12.12 运行时、L2 的 python3.12/site-packages 同大版本，
# 避免源码重建态（3.11）与离线归档态（3.12）两套解释器口径分裂。
# requirements.lock.txt 由 ./scripts/relock.sh 按 --python-version 3.12 解析，
# 与本镜像解释器口径一致（3.11 解析会多带 async-timeout 这个 3.12 不需要的 backport）。
#
# 【与主交付镜像的口径隔离】（依赖层由在线 pip 动态解析改为按锁联网安装）
# 本次部署主交付为自包含归档 xiaoxin-kqs-v2.tar，docker load 后得到 xiaoxin-kqs:v2：
#   三层 L1 精简运行时 / L2 离线依赖展开 / L3 codeload 源码；自带
#   /usr/local/bin/docker-entrypoint.sh 作为 ENTRYPOINT（api / full 分支），
#   config.User=0:0，PATH 含 /opt/yb/runtimes/python/3.12/bin，
#   含 LD_LIBRARY_PATH 与 122 个 vendored 库、Python 3.12 运行时。
# 本文件是「从源码在线重建」的开发态 Dockerfile（FROM python:3.12-slim + 按锁联网安装），
# 重建出的镜像一律打 xiaoxin-kqs:src（见 run.sh 的 BUILD_IMAGE_TAG），
# 绝不使用 xiaoxin-kqs:v2，避免 docker build -t 覆盖已 load 的主交付镜像 tag。
# 重建镜像同为 3.12，但不含归档的 ENTRYPOINT、L1 命令集、3.12.12 运行时与 L2 离线 wheel
# （依赖版本由 requirements.lock.txt 固定、安装时需联网从 index 下载，不保证与归档 L2
# 的 78 个 wheel 逐字相同），不适用于离线部署；离线部署只用 docker load -i xiaoxin-kqs-v2.tar。
# 两条路径的 config 差异：本文件 USER app / 无 ENTRYPOINT / 无 LD_LIBRARY_PATH；
# 主交付镜像 User=0:0 / 有 ENTRYPOINT / 有 LD_LIBRARY_PATH，靠 run.sh --user 覆盖为非 root。

FROM python:3.12-slim

LABEL org.opencontainers.image.title="xiaoxin-kqs" \
      org.opencontainers.image.version="2.0.0" \
      org.opencontainers.image.description="智能知识问答系统（FastAPI + LangGraph）· 源码重建态" \
      org.opencontainers.image.source="https://github.com/yangyu00/xiaoxin_KQS" \
      xiaoxin.kqs.image-role="source-rebuild"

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
# 故工作目录必须是仓库根；.env 由运行时挂载到 /app/.env，不写入镜像层。
# 主交付镜像 config.WorkingDir 同为 /app，L3 层内路径前缀 app/ 即 /app 的内容。
WORKDIR /app

# 依赖层：只复制构建元数据与锁文件，依赖不变时复用缓存，不必重跑 pip。
# requirements.lock.txt 由 ./scripts/relock.sh 生成（--python-version 3.12），
# 固定全部传递依赖的精确版本与 sha256 hash；--require-hashes 让 pip 拒绝任何
# 未锁定 / 被篡改的包。pyproject.toml 仅作为声明源与元数据，构建期不再从它
# 动态解析依赖（tomllib 动态读清单的在线 pip 路径已废弃）。
# 注意这是「联网按锁安装」路径：FROM 在线拉取、pip 按锁从 index 下载 wheel；
# 离线环境请改用主交付归档，其 L2 已离线展开 78 个 wheel。
COPY pyproject.toml README.md requirements.lock.txt ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock.txt

# 应用源码：镜像内仅此一份，配合 PYTHONPATH=/app 直接 import，不做二次安装。
COPY app/ ./app/
RUN python -m compileall -q app \
 && find app -type d -name __pycache__ -prune -exec rm -rf {} + \
 && groupadd --system app \
 && useradd --system --gid app --no-create-home --home-dir /app app \
 && mkdir -p /app/logs \
 && chown -R app:app /app

# loguru 默认写 /app/logs/app.log，故 /app/logs 归 app 用户所有。
# 注意（修正点）：USER app 的 uid/gid 由 groupadd/useradd 动态分配，与 run.sh 的
# --user "$(id -u):$(id -g)" + -v "$(pwd):/app" 不是同一身份。用本镜像且带整个项目
# bind mount 时，必须像 run.sh 那样显式 --user 覆盖；否则容器以 app 身份运行、
# /app 属主是宿主机运行者，/app/logs/app.log 会不可写。
# 主交付镜像 config.User=0:0，同样依赖 --user 在运行时覆盖为非 root。
USER app

# API_PORT / API_HOST 默认值来自 app/core/settings.py
# 主交付镜像 config.ExposedPorts 同为 23333/tcp；run.sh 映射 -p ${PORT}:23333。
EXPOSE 23333

# GET /health 返回 {"status":"healthy","service":"knowledge-qa-system"}
# 主交付镜像 config.Healthcheck 与本行逐字一致；
# run.sh 的 STARTUP_CHECK_SECONDS 默认 120s，与 start-period 20s + interval 30s × retries 3
# = 110s 的判定口径对齐，避免脚本先于 HEALTHCHECK 误报启动失败。
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3)" || exit 1

# 用 python -m uvicorn 而非 console script，避免 PATH 差异；app/main.py 暴露模块级 app。
# 主交付镜像 config.Cmd 与本行一致，另有 Entrypoint=["/bin/sh","/usr/local/bin/docker-entrypoint.sh","api"]
# 在 exec 本 Cmd 前完成 mkdir -p /app/logs 与分支回显；本重建镜像不含该脚本，不设 ENTRYPOINT。
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "23333"]

# 源码重建（联网，仅开发态；不覆盖主交付 tag）：
#   ./scripts/relock.sh       # 仅当 pyproject.toml 依赖声明有改动时执行
#   docker build -t xiaoxin-kqs:src .
#   ./run.sh build            # 等价于上面一行 + 用 xiaoxin-kqs:src 启动
# 主交付镜像（离线，本次部署默认路径）：
#   docker load -i xiaoxin-kqs-v2.tar
#   ./run.sh                  # 或 ./run.sh load，使用 xiaoxin-kqs:v2，不要执行 build
# run.sh 的启动参数两条路径相同（--user / --security-opt / -v / -p / -e SELF_HOST /
# --restart unless-stopped），仅镜像 tag 不同：
#   docker run -dit --name xiaoxin_kqs -p 23333:23333 \
#     --user "$(id -u):$(id -g)" --security-opt seccomp=unconfined \
#     -v "$(pwd):/app" -e "SELF_HOST=<部署机IP>" --restart unless-stopped <镜像tag>
# 配置注入（不 COPY .env；由 run.sh 把整个项目挂到 /app）：
# .env 随项目挂载进入容器；已注入的环境变量优先（load_dotenv override=False），也可用 --env-file。
# 注：镜像内 USER app 会被 --user 覆盖为运行者 uid/gid，挂载后 /app 属主即运行者。
