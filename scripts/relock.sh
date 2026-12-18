#!/usr/bin/env bash
# 重新生成锁文件。修改 pyproject.toml 的 dependencies / dev 后必须执行本脚本，
# 并把生成的 requirements*.lock.txt 一并提交。
#
# 用法：
#   ./scripts/relock.sh
#   UV_DEFAULT_INDEX=https://mirrors.cloud.tencent.com/pypi/simple ./scripts/relock.sh
#
# 需要 uv >= 0.8（https://docs.astral.sh/uv/）。
# --python-version 3.12 与 Dockerfile 的 python:3.12-slim、主交付归档的
# Python 3.12.12 运行时保持一致，保证锁定的版本组合就是实际安装的组合
# （按 3.11 解析会多带 async-timeout 这个 3.12 不需要的 backport 包）。
set -euo pipefail

cd "$(dirname "$0")/.."

command -v uv >/dev/null 2>&1 || {
    echo "错误：未安装 uv，请先安装：https://docs.astral.sh/uv/" >&2
    exit 1
}

export UV_DEFAULT_INDEX="${UV_DEFAULT_INDEX:-https://pypi.org/simple}"

echo "==> 解析运行时依赖（Python 3.12，带 sha256 hash）"
uv pip compile pyproject.toml \
    --python-version 3.12 \
    --generate-hashes \
    --no-emit-options \
    --quiet \
    -o requirements.lock.txt

echo "==> 解析开发依赖（以生产锁为约束，保证公共包版本一致）"
uv pip compile pyproject.toml \
    --extra dev \
    --python-version 3.12 \
    --generate-hashes \
    --no-emit-options \
    --quiet \
    -c requirements.lock.txt \
    -o requirements-dev.lock.txt

echo "==> 校验锁文件与 pyproject.toml 一致"
python scripts/check_lock.py

echo "完成。请提交 requirements.lock.txt 与 requirements-dev.lock.txt。"
