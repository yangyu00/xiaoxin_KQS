#!/usr/bin/env bash
# 一键产出「可直接 docker load 的 tar 包」：
#   ./build-image.sh            -> xiaoxin-kqs-v2.tar
#   IMAGE_TAG=my/img:1 ./build-image.sh
#   OUT_TAR=/path/out.tar ./build-image.sh
#
# 产物是标准 `docker save` 归档，可直接：
#   docker load -i xiaoxin-kqs-v2.tar
#
# 前提：本机已安装 Docker CLI 且 daemon 可达（能 docker build）。
set -euo pipefail

cd "$(dirname "$0")"

IMAGE_TAG="${IMAGE_TAG:-xiaoxin-kqs:v2}"
OUT_TAR="${OUT_TAR:-xiaoxin-kqs-v2.tar}"
PLATFORM="${PLATFORM:-}"          # 例：linux/amd64（交叉构建需 buildx）
BUILD_ARGS=(--tag "$IMAGE_TAG" --file Dockerfile)
if [[ -n "$PLATFORM" ]]; then
    BUILD_ARGS=(--platform "$PLATFORM" "${BUILD_ARGS[@]}")
fi

if ! command -v docker >/dev/null 2>&1; then
    echo "错误：未找到 docker CLI。请在装有 Docker 的机器上执行本脚本。" >&2
    exit 1
fi
if ! docker version >/dev/null 2>&1; then
    echo "错误：Docker daemon 不可达（docker version 失败）。请启动 Docker 后重试。" >&2
    exit 1
fi
if [[ ! -f pyproject.toml || ! -f README.md || ! -d app ]]; then
    echo "错误：构建上下文不完整（缺 pyproject.toml / README.md / app/）。" >&2
    exit 1
fi

echo "==> docker build ${IMAGE_TAG}"
docker build "${BUILD_ARGS[@]}" .

echo "==> docker save -> ${OUT_TAR}"
rm -f "$OUT_TAR"
docker save --output "$OUT_TAR" "$IMAGE_TAG"

# 校验归档确实是 docker load 可识别的 save 格式：manifest.json 存在且 RepoTags 命中。
python3 - "$OUT_TAR" "$IMAGE_TAG" <<'PY'
import json
import sys
import tarfile

path, expected = sys.argv[1], sys.argv[2]
with tarfile.open(path, "r:*") as tf:
    names = tf.getnames()
    if "manifest.json" not in names:
        sys.exit(f"错误：{path} 缺少 manifest.json，不是合法的 docker save 归档")
    manifest = json.load(tf.extractfile("manifest.json"))
    tags = [t for entry in manifest for t in entry.get("RepoTags") or []]
    if expected not in tags:
        sys.exit(f"错误：归档内 RepoTags={tags}，未包含 {expected}")
    layers = sum(len(e.get("Layers", [])) for e in manifest)
    print(f"    校验通过：{len(manifest)} 个镜像、{layers} 个层、RepoTags={tags}")
PY

echo
echo "完成。可直接导入："
echo "  docker load -i ${OUT_TAR}"
echo "然后运行："
echo "  ./load-and-run.sh"
echo "或："
echo "  docker run -d --name xiaoxin-kqs -p 23333:23333 \\"
echo "    -v \"\$(pwd)/.env:/app/.env:ro\" ${IMAGE_TAG}"
