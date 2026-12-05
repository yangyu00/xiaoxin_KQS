# 依据 pyproject.toml 的 requires-python = ">=3.11" 选基础镜像
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# app/core/settings.py 以 Path(__file__).resolve().parents[2] 定位 BASE_DIR，
# 故工作目录必须是仓库根，且 .env 应挂载到 /app/.env
WORKDIR /app

# pyproject.toml 的 readme = "README.md"，构建分发包时需要该文件
COPY pyproject.toml README.md ./
COPY app/ ./app/

RUN python -m pip install --no-cache-dir .

# API_PORT 默认 23333，API_HOST 默认 0.0.0.0（app/core/settings.py）
EXPOSE 23333

# GET /health 返回 {"status":"healthy","service":"knowledge-qa-system"}
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3)" || exit 1

# app/main.py 暴露模块级 app = create_app()；启动命令与 README「快速开始」一致
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "23333"]

# 本文件不 COPY .env：配置与凭据由运行时挂载注入，不写入镜像层。
# docker run -d --name xiaoxin-kqs -p 23333:23333 \
#   -v "$(pwd)/.env:/app/.env:ro" xiaoxin-kqs:latest
