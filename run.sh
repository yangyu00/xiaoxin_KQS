#!/usr/bin/env bash
# 小信知识问答系统（xiaoxin_KQS v2）一键运行
#
# 写法模仿 yangyu00/issue_focus_extraction 的 ReadMe.md：
#   docker build -t xiaoxin:v1 .
#   docker run -dit --name xiaoxin_qa -p 8887-8889:8887-8889 xiaoxin_qa:v1
#
# 本项目的三条运行约束（相对范本的调整）：
#   1. 容器内进程 uid/gid = 执行本脚本的宿主机用户（--user "$(id -u):$(id -g)"）
#   2. --security-opt seccomp=unconfined
#   3. 整个项目目录直接 bind mount 到 /app（不再单独挂 .env）
#      宿主机文件属主本来就是运行者，与 --user 一致，源码 / 日志 / .env 都可直接改。
#
# 用法：
#   ./run.sh              # 默认：导入随包 tar 并启动（离线，推荐）
#   ./run.sh build        # 从 Dockerfile 构建后启动
#   ./run.sh health       # 查一次 /health
#   ./run.sh logs         # 跟随容器日志
#   ./run.sh stop         # 停止并删除容器
#   ./run.sh help         # 帮助
# 可覆盖：IMAGE_TAG / CONTAINER / PORT / IMAGE_TAR / NO_HEALTH
set -euo pipefail

cd "$(dirname "$0")"

# 项目根目录：整个挂进容器，必须取绝对路径，避免 docker -v 把相对路径当成 volume 名
PROJECT_DIR="$(pwd -P)"

# 运行者身份：容器内进程与宿主机文件属主保持一致
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
RUN_USER="${HOST_UID}:${HOST_GID}"

IMAGE_TAG="${IMAGE_TAG:-xiaoxin-kqs:v2}"
CONTAINER="${CONTAINER:-xiaoxin_qa}"
PORT="${PORT:-23333}"
IMAGE_TAR="${IMAGE_TAR:-xiaoxin-kqs-v2.tar}"
MODE="${1:-load}"

usage() {
    cat <<EOF
用法: ./run.sh [load|build|health|logs|stop|help]

  load    默认。docker load 随包 xiaoxin-kqs-v2.tar，再启动容器（离线）
  build   docker build -t <IMAGE_TAG> . 后启动容器（需能拉取 python:3.11-slim）
  health  查询一次 http://127.0.0.1:${PORT}/health
  logs    docker logs -f <CONTAINER>
  stop    docker rm -f <CONTAINER>
  help    显示本帮助

固定策略：
  --user \$(id -u):\$(id -g)          容器内进程与运行者同 uid/gid（当前 ${RUN_USER}）
  --security-opt seccomp=unconfined 关闭 seccomp 过滤
  -v ${PROJECT_DIR}:/app             整个项目可写挂载，源码 / logs / .env 随项目进入容器

环境变量（均有默认值）：
  IMAGE_TAG   镜像标签，默认 xiaoxin-kqs:v2
  CONTAINER   容器名，默认 xiaoxin_qa
  PORT        宿主机端口，默认 23333（容器内固定 23333）
  IMAGE_TAR   离线镜像包，默认 ./xiaoxin-kqs-v2.tar（也会找上两级目录）
  NO_HEALTH=1 启动后跳过 /health 等待

配置：项目根目录的 .env（随整个项目挂载，容器读 /app/.env）。
     换环境时直接改项目里的 .env，或从 .env.example 拷贝。
EOF
}

need_docker() {
    command -v docker >/dev/null 2>&1 || { echo "错误：未找到 docker CLI，请在装有 Docker 的机器上执行。" >&2; exit 1; }
    docker version >/dev/null 2>&1 || { echo "错误：Docker daemon 不可达（docker version 失败）。" >&2; exit 1; }
}

# 整个项目要挂进 /app，启动前必须确认目录内容完整；
# loguru 写 logs/app.log（相对 WORKDIR /app），故 logs/ 需存在且属运行者。
require_project() {
    [[ -f "${PROJECT_DIR}/pyproject.toml" && -f "${PROJECT_DIR}/README.md" \
       && -d "${PROJECT_DIR}/app" ]] || {
        echo "错误：${PROJECT_DIR} 不是完整的项目目录（缺 pyproject.toml / README.md / app/）。" >&2
        echo "      整个项目会挂载到 /app，请把 run.sh 放在项目根目录执行。" >&2
        exit 1
    }
    if [[ ! -f "${PROJECT_DIR}/.env" ]]; then
        echo "错误：找不到 ${PROJECT_DIR}/.env。" >&2
        echo "      凭据不写入镜像，随整个项目挂载后容器读 /app/.env；" >&2
        echo "      请从 .env.example 拷贝并填好后再运行。" >&2
        exit 1
    fi
    mkdir -p "${PROJECT_DIR}/logs"
    echo "==> 项目目录: ${PROJECT_DIR} | 运行者: uid=${HOST_UID} gid=${HOST_GID}"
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
    echo "==> docker build -t ${IMAGE_TAG} ."
    docker build -t "$IMAGE_TAG" .
}

start_container() {
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    echo "==> docker run -dit --name ${CONTAINER} --user ${RUN_USER} --security-opt seccomp=unconfined -p ${PORT}:23333 -v ${PROJECT_DIR}:/app ${IMAGE_TAG}"
    docker run -dit \
        --name "$CONTAINER" \
        --user "$RUN_USER" \
        --security-opt seccomp=unconfined \
        -p "${PORT}:23333" \
        -v "${PROJECT_DIR}:/app" \
        --restart unless-stopped \
        "$IMAGE_TAG"
}

# docker exec 也显式带上同一身份，避免健康检查回退路径用镜像默认用户
exec_python_health() {
    docker exec --user "$RUN_USER" "$CONTAINER" python -c "$1"
}

wait_health() {
    if [[ "${NO_HEALTH:-0}" == "1" ]]; then
        echo "==> 已跳过 /health 等待（NO_HEALTH=1）"
        return 0
    fi
    local i
    for i in $(seq 1 30); do
        if exec_python_health \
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
        exec_python_health \
            "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=3).read().decode())"
    fi
}

print_tips() {
    cat <<EOF

容器已启动：${CONTAINER}（镜像 ${IMAGE_TAG}）
运行身份：  ${RUN_USER}（与执行 ./run.sh 的用户一致）
项目挂载：  ${PROJECT_DIR} -> /app（可写；改源码 / .env 后重启容器生效）
安全选项：  seccomp=unconfined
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
        need_docker; require_project; do_load; start_container; wait_health; print_tips
        ;;
    build)
        need_docker; require_project; do_build; start_container; wait_health; print_tips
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
