#!/usr/bin/env bash
# 小信知识问答系统一键运行。完整口径见 README；本脚本只保留运行逻辑。
# 固定约束：--user "$(id -u):$(id -g)"、--security-opt seccomp=unconfined、
# 整个项目目录挂载到 /app；build 与已导入镜像两个 tag 严格隔离，互不覆盖。
set -euo pipefail

cd "$(dirname "$0")"

# 项目根目录：整个挂进容器，必须取绝对路径，避免 docker -v 把相对路径当成 volume 名
PROJECT_DIR="$(pwd -P)"

# 运行者身份：容器内进程与宿主机文件属主保持一致
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
RUN_USER="${HOST_UID}:${HOST_GID}"

IMAGE_TAG="${IMAGE_TAG:-xiaoxin-kqs:v2}"          # 已导入镜像（由部署方提供）
BUILD_IMAGE_TAG="${BUILD_IMAGE_TAG:-xiaoxin-kqs:src}"  # 源码重建镜像，与主 tag 隔离
ARCHIVE="${ARCHIVE:-xiaoxin-kqs-v2.tar}"          # 导入用归档文件名（仓库不含）
CONTAINER="${CONTAINER:-xiaoxin_kqs}"
PORT="${PORT:-23333}"
# 与镜像 HEALTHCHECK（start-period 20s + interval 30s × retries 3 = 110s）对齐
STARTUP_CHECK_SECONDS="${STARTUP_CHECK_SECONDS:-120}"
MODE="${1:-start}"

usage() {
    cat <<EOF
用法: ./run.sh [start|load|build|image|health|logs|stop|help]

  start   默认。用已导入的镜像 <IMAGE_TAG> 启动（需提前 docker load）
  load    导入 <ARCHIVE> 后启动（归档由部署方提供）
  build   docker build -t <BUILD_IMAGE_TAG> . 后启动（默认 xiaoxin-kqs:src）
  image   打印 <IMAGE_TAG> 的 RepoTags / User / Entrypoint / Cmd
  health / logs / stop   查健康 / 跟日志 / 停止容器
  help    显示本帮助

固定策略：--user ${RUN_USER}、--security-opt seccomp=unconfined、-v ${PROJECT_DIR}:/app

可覆盖环境变量（均有默认值）：
  IMAGE_TAG / BUILD_IMAGE_TAG / ARCHIVE / CONTAINER / PORT
  STARTUP_CHECK_SECONDS(默认 120) / NO_HEALTH / SELF_HOST / SKIP_LOCK_CHECK

配置：.env 随整个项目挂载，容器读 /app/.env；本机地址写 \${SELF_HOST}，
      MINIO_HOST 为固定地址。字段模板见 .env.example，详见 README。
EOF
}

need_docker() {
    command -v docker >/dev/null 2>&1 || { echo "错误：未找到 docker CLI，请在装有 Docker 的机器上执行。" >&2; exit 1; }
    docker version >/dev/null 2>&1 || { echo "错误：Docker daemon 不可达（docker version 失败）。" >&2; exit 1; }
}

# 启动前确认目标镜像确实存在：避免把「镜像不存在」误报成 docker run 的含糊错误。
# 两个 tag 都只提供运行时 + 依赖层，源码 / .env / logs 一律由 -v 挂载提供。
require_image() {
    local tag="$1"
    docker image inspect "$tag" >/dev/null 2>&1 || {
        echo "错误：本机找不到镜像 ${tag}。" >&2
        echo "      导入镜像：docker load -i ${ARCHIVE}（或 ./run.sh load）；" >&2
        echo "      联网开发态：./run.sh build 生成 ${BUILD_IMAGE_TAG}。" >&2
        exit 1
    }
}

# 整个项目要挂进 /app，启动前必须确认目录内容完整；
# loguru 写 logs/app.log（相对 WORKDIR /app），故 logs/ 需存在且属运行者。
require_project() {
    [[ -f "${PROJECT_DIR}/pyproject.toml" && -f "${PROJECT_DIR}/README.md" \
       && -d "${PROJECT_DIR}/app" ]] || {
        echo "错误：${PROJECT_DIR} 不是完整的项目目录（缺 pyproject.toml / README.md / app/）。" >&2
        echo "      整个项目会挂载到 /app，请把 run.sh 放在项目根目录执行。" >&2
        echo "      镜像只提供运行时与依赖，源码一律由 -v 提供；宿主机须有完整项目目录。" >&2
        exit 1
    }
    if [[ ! -f "${PROJECT_DIR}/.env" ]]; then
        echo "错误：找不到 ${PROJECT_DIR}/.env。" >&2
        echo "      .env 不写入镜像，随整个项目挂载后容器读 /app/.env；" >&2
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
# 自动探测部署机出口 IP；失败返回空串，不影响显式指定 / .env 填值路径
auto_detect_ip() {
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
    return 0
}

# 镜像只提供依赖层、源码由 -v 挂载，两者可能来自不同交付批次。
# 比对镜像内记录的锁摘要与宿主机 requirements.lock.txt，不一致只告警，
# 由部署方决定重建镜像（./run.sh build）还是换用匹配的交付镜像。
check_lock_alignment() {
    [[ "${SKIP_LOCK_CHECK:-0}" == "1" ]] && return 0
    local tag="$1" host_sha image_sha
    if command -v sha256sum >/dev/null 2>&1; then
        host_sha="$(sha256sum "${PROJECT_DIR}/requirements.lock.txt" | cut -d' ' -f1)"
    elif command -v python3 >/dev/null 2>&1; then
        host_sha="$(python3 -c "
import hashlib, sys
print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())
" "${PROJECT_DIR}/requirements.lock.txt")"
    else
        return 0
    fi
    image_sha="$(docker run --rm --entrypoint python "$tag" -c \
        "print(open('/opt/kqs/lock.sha256').read().strip())" 2>/dev/null || true)"
    if [[ -z "$image_sha" ]]; then
        echo "警告：镜像 ${tag} 未带锁摘要（旧交付镜像），无法核对依赖层与源码锁是否一致。" >&2
    elif [[ "$host_sha" != "$image_sha" ]]; then
        echo "警告：${tag} 的依赖锁与项目 requirements.lock.txt 不一致" >&2
        echo "      镜像=${image_sha:0:12}… 项目=${host_sha:0:12}…；改过依赖请 ./run.sh build" >&2
    else
        echo "==> 依赖锁对齐：${host_sha:0:12}…（镜像 ${tag}）"
    fi
}

detect_self_host() {
    if [[ -n "${SELF_HOST:-}" ]]; then
        printf '%s' "$SELF_HOST"
        return 0
    fi
    # 提前探测一次：仅用于与 .env 填值比对告警，不改变「显式 > .env > 自动探测」的优先级
    local detected
    detected="$(auto_detect_ip)"
    if [[ -f "${PROJECT_DIR}/.env" ]]; then
        local raw val
        while IFS= read -r raw || [[ -n "$raw" ]]; do
            [[ "$raw" =~ ^[[:space:]]*SELF_HOST=(.*)$ ]] || continue
            val="${BASH_REMATCH[1]}"
            val="${val%\"}"
            val="${val#\"}"
            if [[ -n "$val" ]]; then
                if [[ -n "$detected" && "$val" != "$detected" ]]; then
                    echo "警告：.env 的 SELF_HOST=${val} 与自动探测的部署机 IP ${detected} 不一致；" >&2
                    echo "      按优先级仍使用 .env 填值。换服务器请更新 .env 的 SELF_HOST，" >&2
                    echo "      或留空该行让 ./run.sh 自动探测；MINIO_HOST 为固定地址，不随之变化。" >&2
                fi
                printf '%s' "$val"
                return 0
            fi
        done < "${PROJECT_DIR}/.env"
    fi
    if [[ -n "$detected" ]]; then
        printf '%s' "$detected"
        return 0
    fi
    return 1
}

do_load() {
    if [[ -f "${PROJECT_DIR}/${ARCHIVE}" ]]; then
        echo "==> docker load -i ${ARCHIVE}（导入部署方提供的归档）"
        docker load -i "${PROJECT_DIR}/${ARCHIVE}"
    else
        echo "==> 项目目录未找到 ${ARCHIVE}，假定 ${IMAGE_TAG} 已由使用者手动导入"
    fi
}

do_build() {
    if [[ "$BUILD_IMAGE_TAG" == "$IMAGE_TAG" ]]; then
        echo "错误：源码重建 tag 与已导入镜像 tag 相同（${IMAGE_TAG}），" >&2
        echo "      docker build -t 会覆盖已导入的镜像。" >&2
        echo "      请恢复默认 BUILD_IMAGE_TAG=xiaoxin-kqs:src，或另指定不冲突的 tag。" >&2
        exit 1
    fi
    # 构建前置：声明与锁一致性由离线脚本校验，避免依赖表改了却没重生成锁文件。
    if command -v python >/dev/null 2>&1; then
        python scripts/check_lock.py
    else
        python3 scripts/check_lock.py
    fi
    echo "==> docker build -t ${BUILD_IMAGE_TAG} .（源码重建，不覆盖 ${IMAGE_TAG}）"
    docker build -t "$BUILD_IMAGE_TAG" .
}

start_container() {
    RESOLVED_SELF_HOST="$(detect_self_host)" || {
        echo "错误：无法自动获取部署机 IP，请显式指定：SELF_HOST=<IP> ./run.sh" >&2
        exit 1
    }
    echo "==> 部署机地址 SELF_HOST=${RESOLVED_SELF_HOST}（.env 内 \${SELF_HOST} 引用它；MINIO_HOST 为固定地址）"
    check_lock_alignment "$IMAGE_TAG"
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
    for i in $(seq 1 "${STARTUP_CHECK_SECONDS}"); do
        if exec_python_health \
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:23333/health', timeout=2)" \
            >/dev/null 2>&1; then
            echo "==> /health 就绪（等待 ${i}s / 上限 ${STARTUP_CHECK_SECONDS}s）"
            return 0
        fi
        sleep 1
    done
    echo "错误：${STARTUP_CHECK_SECONDS} 秒内 /health 未就绪，最近日志：" >&2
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

do_image() {
    docker image inspect "$IMAGE_TAG" \
        --format 'RepoTags={{json .RepoTags}} User={{.Config.User}} Entrypoint={{json .Config.Entrypoint}} Cmd={{json .Config.Cmd}} WorkingDir={{.Config.WorkingDir}}'
}

print_tips() {
    cat <<EOF

容器已启动：${CONTAINER}（镜像 ${IMAGE_TAG}）
部署机地址：SELF_HOST=${RESOLVED_SELF_HOST}（.env 内 \${SELF_HOST} 统一引用）
运行身份：  ${RUN_USER}（与执行 ./run.sh 的用户一致）
项目挂载：  ${PROJECT_DIR} -> /app（可写；改源码 / .env 后重启容器生效）
安全选项：  seccomp=unconfined
健康检查：  ./run.sh health          或 curl -s http://127.0.0.1:${PORT}/health
镜像核对：  ./run.sh image           （核对镜像来源；User 一律由 --user 覆盖）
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
        need_docker; require_project; require_image "$IMAGE_TAG"; start_container; wait_health; print_tips
        ;;
    load)
        need_docker; require_project; do_load; require_image "$IMAGE_TAG"; start_container; wait_health; print_tips
        ;;
    build)
        need_docker; require_project; do_build
        IMAGE_TAG="$BUILD_IMAGE_TAG"
        require_image "$IMAGE_TAG"; start_container; wait_health; print_tips
        ;;
    image)
        need_docker; require_image "$IMAGE_TAG"; do_image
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
