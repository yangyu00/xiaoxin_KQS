# syntax=docker/dockerfile:1
# 运行时 + 依赖载体镜像：镜像只提供 Python 3.12、时区与按锁安装的依赖层；
# app/ 源码、.env 与 logs/ 由 `docker run -v <项目根>:/app` 提供，进程身份由 --user 覆盖。
# 不带 -v 直接跑会因找不到 app 包而失败（fail fast）。构建与运行见 README「Docker 常驻」。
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

# 时间口径依赖容器本地时区（见 README「已知约束」）。
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
 && echo "${TZ}" > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

# settings.py 以 Path(__file__).resolve().parents[2] 定位 BASE_DIR，工作目录必须是仓库根。
WORKDIR /app

# 锁文件放镜像自有路径避免被挂载卷遮蔽语义混淆；--require-hashes 拒绝未锁定 / 被篡改的包。
COPY requirements.lock.txt /opt/kqs/requirements.lock.txt
RUN python -m pip install --no-cache-dir --require-hashes -r /opt/kqs/requirements.lock.txt
# 记录镜像内依赖层对应的锁摘要；run.sh 启动时与挂载卷的锁文件比对，
# 避免「新源码 + 旧依赖层」的隐性错配（只告警，不阻断启动）。
RUN python -c "import hashlib, pathlib; p = pathlib.Path('/opt/kqs/requirements.lock.txt'); pathlib.Path('/opt/kqs/lock.sha256').write_text(hashlib.sha256(p.read_bytes()).hexdigest() + '\n')"

# 不设 USER：由 run.sh 的 --user "$(id -u):$(id -g)" 覆盖为宿主机运行者。
EXPOSE 23333

# /health 只表示进程存活；编排系统的 readinessProbe 应指向 /ready（见 README）。
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3)" || exit 1

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "23333"]
