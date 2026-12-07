#!/usr/bin/env bash
# 小信知识问答系统（xiaoxin_KQS v2）一键运行
#
# 写法模仿 yangyu00/issue_focus_extraction 的 ReadMe.md：
#   docker build -t xiaoxin:v1 .
#   docker run -dit --name xiaoxin_qa -p 8887-8889:8887-8889 xiaoxin_qa:v1
# 本项目的镜像标签、端口与 .env 挂载按 app/core/settings.py、随包 Dockerfile 调整。
#
# 用法：
#   ./run.sh              # 默认：导入随包 tar 并启动（离线，推荐）
#   ./run.sh build        # 从 Dockerfile 构建后启动
#   ./run.sh health       # 查一次 /health
#   ./run.sh logs         # 跟随容器日志
#   ./run.sh stop         # 停止并删除容器
#   ./run.sh help         # 帮助
# 可覆盖：IMAGE_TAG / CONTAINER / PORT / ENV_FILE / IMAGE_TAR / NO_HEALTH
set -euo pipefail

cd "$(dirname "$0")"

IMAGE_TAG="${IMAGE_TAG:-xiaoxin-kqs:v2}"
CONTAINER="${CONTAINER:-xiaoxin_qa}"
PORT="${PORT:-23333}"
ENV_FILE="${ENV_FILE:-.env}"
IMAGE_TAR="${IMAGE_TAR:-xiaoxin-kqs-v2.tar}"
MODE="${1:-load}"

usage() {
    cat <<'EOF'
用法: ./run.sh [load|build|health|logs|stop|help]

  load    默认。docker load 随包 xiaoxin-kqs-v2.tar，再启动容器（离线）
  build   docker build -t <IMAGE_TAG> . 后启动容器（需能拉取 python:3.11-slim）
  health  查询一次 http://127.0.0.1:<PORT>/health
  logs    docker logs -f <CONTAINER>
  stop    docker rm -f <CONTAINER>
  help    显示本帮助

环境变量（均有默认值）：
  IMAGE_TAG   镜像标签，默认 xiaoxin-kqs:v2
  CONTAINER   容器名，默认 xiaoxin_qa
  PORT        宿主机端口，默认 23333（容器内固定 23333）
  ENV_FILE    挂载到 /app/.env 的配置文件，默认 ./.env
  IMAGE_TAR   离线镜像包，默认 ./xiaoxin-kqs-v2.tar（也会找上一级目录）
  NO_HEALTH=1 启动后跳过 /health 等待
EOF
}

need_docker() {
    command -v docker >/dev/null 2>&1 || { echo "错误：未找到 docker CLI，请在装有 Docker 的机器上执行。" >&2; exit 1; }
    docker version >/dev/null 2>&1 || { echo "错误：Docker daemon 不可达（docker version 失败）。" >&2; exit 1; }
}

find_tar() {
    # 镜像包可能与本脚本同目录，也可能在解压后的上一级 / 上两级目录
    local candidate
    for candidate in "$IMAGE_TAR" "../$IMAGE_TAR" "../../$IMAGE_TAR"; do
        if [[ -f "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

# 转成绝对路径，避免 docker -v 把相对路径当成 volume 名
env_path() {
    if [[ ! -f "$ENV_FILE" ]]; then
        echo "错误：找不到 ${ENV_FILE}。凭据不写入镜像，必须挂载 .env；" >&2
        echo "      请从 .env.example 拷贝并填好后再运行。" >&2
        return 1
    fi
    printf '%s/%s\n' "$(cd "$(dirname "$ENV_FILE")" && pwd -P)" "$(basename "$ENV_FILE")"
}

do_load() {
    local tar
    tar="$(find_tar)" || {
        echo "错误：找不到 ${IMAGE_TAR}（当前目录与上两级目录都找过）。" >&2
        echo "      可设置 IMAGE_TAR=/path/to/xiaoxin-kqs-v2.tar，或改用 ./run.sh build。" >&2
        exit 1
    }
    echo "==> docker load -i ${tar}"
    docker load -i "$tar"
    docker image inspect "$IMAGE_TAG" >/dev/null 2>&1 || {
        echo "错误：导入后未找到镜像 ${IMAGE_TAG}，请用 docker images 确认 RepoTags。" >&2
        exit 1
    }
}

do_build() {
    [[ -f Dockerfile && -f pyproject.toml && -f README.md && -d app ]] || {
        echo "错误：当前目录缺少 Dockerfile / pyproject.toml / README.md / app/，无法构建。" >&2
        exit 1
    }
    echo "==> docker build -t ${IMAGE_TAG} ."
    docker build -t "$IMAGE_TAG" .
}

start_container() {
    local envp
    envp="$(env_path)" || exit 1
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    echo "==> docker run -dit --name ${CONTAINER} -p ${PORT}:23333 -v ${envp}:/app/.env:ro ${IMAGE_TAG}"
    docker run -dit \
        --name "$CONTAINER" \
        -p "${PORT}:23333" \
        -v "${envp}:/app/.env:ro" \
        --restart unless-stopped \
        "$IMAGE_TAG"
}

wait_health() {
    if [[ "${NO_HEALTH:-0}" == "1" ]]; then
        echo "==> 已跳过 /health 等待（NO_HEALTH=1）"
        return 0
    fi
    local i
    for i in $(seq 1 30); do
        if docker exec "$CONTAINER" python -c \
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=2)" \
            >/dev/null 2>&1; then
            echo "==> /health 就绪"
            return 0
        fi
        sleep 1
    done
    echo "错误：30 秒内 /health 未就绪，最近日志：" >&2
    docker logs --tail 80 "$CONTAINER" >&2 || true
    return 1
}

do_health() {
    if command -v curl >/dev/null 2>&1 \
        && curl -fsS "http://127.0.0.1:${PORT}/health" 2>/dev/null; then
        printf '\n'
    else
        docker exec "$CONTAINER" python -c \
            "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3).read().decode())"
    fi
}

print_tips() {
    cat <<EOF

容器已启动：${CONTAINER}（镜像 ${IMAGE_TAG}）
健康检查：  ./run.sh health          或 curl -s http://127.0.0.1:${PORT}/health
流式问答：  curl -N -X POST http://127.0.0.1:${PORT}/ask \\
            -H 'Content-Type: application/json' -d '{"question":"怎么重置密码"}'
相似检索：  curl -s -X POST http://127.0.0.1:${PORT}/getSimilarQA \\
            -H 'Content-Type: application/json' -d '{"query":"密码重置"}'
查看日志：  ./run.sh logs
排障标识：  响应头 X-Request-ID 与日志中的 request_id 一致
停止容器：  ./run.sh stop
EOF
}

case "$MODE" in
    load)
        need_docker; do_load; start_container; wait_health; print_tips
        ;;
    build)
        need_docker; do_build; start_container; wait_health; print_tips
        ;;
    health)
        need_docker; do_health
        ;;
    logs)
        need_docker; docker logs -f "$CONTAINER"
        ;;
    stop)
        need_docker
        docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
        echo "已停止并删除容器：${CONTAINER}"
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        echo "未知参数：${MODE}" >&2
        usage >&2
        exit 1
        ;;
esac
