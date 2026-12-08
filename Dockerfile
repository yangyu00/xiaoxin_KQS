# syntax=docker/dockerfile:1
# 小信知识问答系统 · v2（LLM 全量基础能力版）
# 基础镜像依据 pyproject.toml 的 requires-python = ">=3.11"。

FROM python:3.11-slim

LABEL org.opencontainers.image.title="xiaoxin-kqs" \
      org.opencontainers.image.version="2.0.0" \
      org.opencontainers.image.description="智能知识问答系统（FastAPI + LangGraph）" \
      org.opencontainers.image.source="https://github.com/yangyu00/xiaoxin_KQS"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    TZ=Asia/Shanghai

# 项目时间口径依赖宿主机本地时区（README「时间口径」）：镜像内固定时区，
# 避免不同宿主机 TZ 漂移导致 parse_time_range / compute_cycle 结果不一致。
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
 && echo "${TZ}" > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

# app/core/settings.py 以 Path(__file__).resolve().parents[2] 定位 BASE_DIR，
# 故工作目录必须是仓库根；.env 由运行时挂载到 /app/.env，不写入镜像层。
WORKDIR /app

# 依赖层：只复制构建元数据，依赖不变时复用缓存，不必重跑 pip。
# 依赖清单从 pyproject.toml 读取（Python 3.11 内置 tomllib），避免手写清单漂移；
# 自动包含 v2 新增的 jsonschema>=4.20。
COPY pyproject.toml README.md ./
RUN python -m pip install --upgrade pip \
 && python -c "import subprocess,sys,tomllib; d=tomllib.load(open('pyproject.toml','rb')); subprocess.check_call([sys.executable,'-m','pip','install','--no-cache-dir',*d['project']['dependencies']])"

# 应用源码：镜像内仅此一份，配合 PYTHONPATH=/app 直接 import，不做二次安装。
COPY app/ ./app/
RUN python -m compileall -q app \
 && find app -type d -name __pycache__ -prune -exec rm -rf {} + \
 && groupadd --system app \
 && useradd --system --gid app --no-create-home --home-dir /app app \
 && mkdir -p /app/logs \
 && chown -R app:app /app

# loguru 默认写 /app/logs/app.log，故 /app/logs 归 app 用户所有。
USER app

# API_PORT / API_HOST 默认值来自 app/core/settings.py
EXPOSE 23333

# GET /health 返回 {"status":"healthy","service":"knowledge-qa-system"}
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3)" || exit 1

# 用 python -m uvicorn 而非 console script，避免 PATH 差异；app/main.py 暴露模块级 app。
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "23333"]

# 配置注入（不 COPY .env；由 run.sh 把整个项目挂到 /app）：
#   docker run -dit --name xiaoxin_kqs -p 23333:23333 \
#     --user "$(id -u):$(id -g)" --security-opt seccomp=unconfined \
#     -v "$(pwd):/app" --restart unless-stopped xiaoxin-kqs:v2
# .env 随项目挂载进入容器；已注入的环境变量优先（load_dotenv override=False），也可用 --env-file。
# 注：镜像内 USER app 会被 --user 覆盖为运行者 uid/gid，挂载后 /app 属主即运行者。
