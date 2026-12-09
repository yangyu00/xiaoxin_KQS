#!/usr/bin/env bash
# 小信知识问答系统（xiaoxin_KQS v2）一键运行
#
# 写法模仿 yangyu00/issue_focus_extraction 的 ReadMe.md：
#   docker build -t xiaoxin:v1 .
#   docker run -dit --name xiaoxin_kqs -p 8887-8889:8887-8889 xiaoxin_kqs:v1
#
# 本项目的三条运行约束（相对范本的调整）：
#   1. 容器内进程 uid/gid = 执行本脚本的宿主机用户（--user "$(id -u):$(id -g)"）
#   2. --security-opt seccomp=unconfined
#   3. 整个项目目录直接 bind mount 到 /app（不再单独挂 .env）
#      宿主机文件属主本来就是运行者，与 --user 一致，源码 / 日志 / .env 都可直接改。
#
# 用法：
#   ./run.sh              # 默认：直接用已导入的镜像启动（镜像由使用者手动 docker load）
#   ./run.sh build        # 从 Dockerfile 构建后启动
#   ./run.sh health       # 查一次 /health
#   ./run.sh logs         # 跟随容器日志
#   ./run.sh stop         # 停止并删除容器
#   ./run.sh help         # 帮助
# 可覆盖：IMAGE_TAG / CONTAINER / PORT / NO_HEALTH
set -euo pipefail

cd "$(dirname "$0")"

# 项目根目录：整个挂进容器，必须取绝对路径，避免 docker -v 把相对路径当成 volume 名
PROJECT_DIR="$(pwd -P)"

# 运行者身份：容器内进程与宿主机文件属主保持一致
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
RUN_USER="${HOST_UID}:${HOST_GID}"

IMAGE_TAG="${IMAGE_TAG:-xiaoxin-kqs:v2}"
CONTAINER="${CONTAINER:-xiaoxin_kqs}"
PORT="${PORT:-23333}"
MODE="${1:-start}"

usage() {
    cat <<EOF
用法: ./run.sh [start|build|health|logs|stop|help]

  start   默认。直接用镜像 <IMAGE_TAG> 启动容器（镜像需提前手动 docker load，脚本不查找/导入 tar 包）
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
  IMAGE_TAG   镜像标签，默认 xiaoxin-kqs:v2（需已存在于本机 docker images）
  CONTAINER   容器名，默认 xiaoxin_kqs
  PORT        宿主机端口，默认 23333（容器内固定 23333）
  NO_HEALTH=1 启动后跳过 /health 等待

配置：项目根目录的 .env（随整个项目挂载，容器读 /app/.env）。
     本机地址统一写 \${SELF_HOST}（共 10 处），不再写死 IP。
     ./run.sh 自动探测部署机 IP 并以 -e SELF_HOST 注入，换服务器零改动；
     多网卡/探测不准时用 SELF_HOST=<IP> ./run.sh 显式指定，
     也可直接给 .env 里的 SELF_HOST 填值。字段模板见 .env.example。

镜像准备：自行执行 docker load -i <归档>.tar 或 ./run.sh build；
         脚本启动时不再查找 / 导入任何 tar 包。旧参数 load 仅作兼容，等价于 start。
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

# ── 部署机地址解析 ────────────────────────────────────────────
# 优先级：显式 SELF_HOST 环境变量 > .env 中非空值 > 自动探测本机出口 IP。
# 解析结果以 -e 注入容器；load_dotenv(override=False) 保证它优先于 .env，
# 并供 .env 内所有 ${SELF_HOST} 插值（python-dotenv 默认开启变量展开）。
detect_self_host() {
    if [[ -n "${SELF_HOST:-}" ]]; then
        printf '%s' "$SELF_HOST"
        return 0
    fi
    if [[ -f "${PROJECT_DIR}/.env" ]]; then
        local raw val
        while IFS= read -r raw || [[ -n "$raw" ]]; do
            [[ "$raw" =~ ^[[:space:]]*SELF_HOST=(.*)$ ]] || continue
            val="${BASH_REMATCH[1]}"
            val="${val%\"}"
            val="${val#\"}"
            if [[ -n "$val" ]]; then
                printf '%s' "$val"
                return 0
            fi
        done < "${PROJECT_DIR}/.env"
    fi
    local line candidate
    if command -v ip >/dev/null 2>&1; then
        line="$(ip -4 route get 1.1.1.1 2>/dev/null || true)"
        if [[ "$line" =~ src\ ([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+) ]]; then
            printf '%s' "${BASH_REMATCH[1]}"
            return 0
        fi
    fi
    if command -v hostname >/dev/null 2>&1; then
        for candidate in $(hostname -I 2>/dev/null); do
            if [[ "$candidate" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
                printf '%s' "$candidate"
                return 0
            fi
        done
    fi
    return 1
}

do_build() {
    echo "==> docker build -t ${IMAGE_TAG} ."
    docker build -t "$IMAGE_TAG" .
}

start_container() {
    RESOLVED_SELF_HOST="$(detect_self_host)" || {
        echo "错误：无法自动获取部署机 IP，请显式指定：SELF_HOST=<IP> ./run.sh" >&2
        exit 1
    }
    echo "==> 部署机地址 SELF_HOST=${RESOLVED_SELF_HOST}（.env 内 \${SELF_HOST} 全部引用它）"
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    echo "==> docker run -dit --name ${CONTAINER} --user ${RUN_USER} --security-opt seccomp=unconfined -p ${PORT}:23333 -e SELF_HOST=${RESOLVED_SELF_HOST} -v ${PROJECT_DIR}:/app ${IMAGE_TAG}"
    docker run -dit \
        --name "$CONTAINER" \
        --user "$RUN_USER" \
        --security-opt seccomp=unconfined \
        -p "${PORT}:23333" \
        -e "SELF_HOST=${RESOLVED_SELF_HOST}" \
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
部署机地址：SELF_HOST=${RESOLVED_SELF_HOST}（.env 内 \${SELF_HOST} 统一引用）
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
    start|run)
        need_docker; require_project; start_container; wait_health; print_tips
        ;;
    build)
        need_docker; require_project; do_build; start_container; wait_health; print_tips
        ;;
    load)
        # 兼容旧命令：镜像由使用者手动导入，这里不再查找 / 导入 tar 包
        echo "==> load 参数仅作兼容：镜像请手动 docker load -i <归档>.tar，脚本直接用 ${IMAGE_TAG} 启动"
        need_docker; require_project; start_container; wait_health; print_tips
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
