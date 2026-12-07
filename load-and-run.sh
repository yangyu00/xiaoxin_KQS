#!/usr/bin/env bash
# 从 build-image.sh 产出的 tar 包导入并启动容器。
#   ./load-and-run.sh
#   IMAGE_TAR=/path/x.tar PORT=8080 ENV_FILE=/path/.env ./load-and-run.sh
set -euo pipefail

cd "$(dirname "$0")"

# 随交付的 tar 包可能与本目录同级（zip 解压后的父目录），两处都找一下
if [[ -z "${IMAGE_TAR:-}" ]]; then
    if [[ -f "xiaoxin-kqs-v2.tar" ]]; then
        IMAGE_TAR="xiaoxin-kqs-v2.tar"
    elif [[ -f "../xiaoxin-kqs-v2.tar" ]]; then
        IMAGE_TAR="../xiaoxin-kqs-v2.tar"
    else
        IMAGE_TAR="xiaoxin-kqs-v2.tar"
    fi
fi
IMAGE_TAG="${IMAGE_TAG:-xiaoxin-kqs:v2}"
ENV_FILE="${ENV_FILE:-.env}"
PORT="${PORT:-23333}"
CONTAINER="${CONTAINER:-xiaoxin-kqs}"

if ! command -v docker >/dev/null 2>&1 || ! docker version >/dev/null 2>&1; then
    echo "错误：需要可用的 Docker CLI 与 daemon。" >&2
    exit 1
fi
if [[ ! -f "$IMAGE_TAR" ]]; then
    echo "错误：找不到 ${IMAGE_TAR}，请先执行 ./build-image.sh。" >&2
    exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
    echo "错误：找不到 ${ENV_FILE}。凭据不写入镜像，必须运行时挂载。" >&2
    exit 1
fi

echo "==> docker load -i ${IMAGE_TAR}"
docker load -i "$IMAGE_TAR"

docker rm -f "$CONTAINER" >/dev/null 2>&1 || true

echo "==> docker run (port ${PORT} -> 23333)"
docker run -d \
    --name "$CONTAINER" \
    -p "${PORT}:23333" \
    -v "$(realpath "$ENV_FILE"):/app/.env:ro" \
    --restart unless-stopped \
    "$IMAGE_TAG"

echo
echo "健康检查： curl -s http://127.0.0.1:${PORT}/health"
echo "查看日志： docker logs -f ${CONTAINER}"
echo "排障标识： 响应头 X-Request-ID 与日志中的 request_id 一致"
