"""部署形态契约：以「整目录挂载 + --user 覆盖」为唯一口径（纯文本静态校验）。

防止 Dockerfile 回退成「镜像内自带源码 + USER app + chown」那条被挂载遮蔽的路径。
不依赖 docker CLI / daemon，属于纯逻辑单元测试。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _dockerfile_instructions() -> list[str]:
    """去掉注释与空行，只看真正会执行的 Dockerfile 指令。"""
    return [
        line.strip()
        for line in _text("Dockerfile").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def test_image_only_installs_locked_deps():
    instructions = _dockerfile_instructions()
    joined = "\n".join(instructions)

    # 镜像内 /app 是空挂载点：不复制源码 / 元数据 / 凭据，不建应用用户、不改属主
    for banned in (
        "COPY app/", "COPY pyproject.toml", "COPY README.md", "COPY .env",
        "USER ", "chown", "groupadd", "useradd", "mkdir -p /app/logs",
    ):
        assert banned not in joined, banned

    assert "FROM python:3.12-slim" in joined
    assert "WORKDIR /app" in joined
    assert "COPY requirements.lock.txt /opt/kqs/requirements.lock.txt" in joined
    assert "--require-hashes -r /opt/kqs/requirements.lock.txt" in joined
    assert "PYTHONPATH=/app" in joined
    assert "TZ=Asia/Shanghai" in joined


def test_image_keeps_runtime_contract():
    joined = "\n".join(_dockerfile_instructions())
    assert "EXPOSE 23333" in joined
    assert "HEALTHCHECK" in joined
    assert "app.main:app" in joined  # CMD 仍由挂载卷提供 app 包
    assert '"0.0.0.0", "--port", "23333"' in joined


def test_build_context_is_lockfile_only():
    lines = [
        line.strip() for line in _text(".dockerignore").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert lines == ["*", "!Dockerfile", "!requirements.lock.txt"]
    assert _text("Dockerfile").count("requirements.lock.txt") >= 1


def test_run_sh_mount_and_user_are_the_only_sources():
    script = _text("run.sh")
    assert '-v "${PROJECT_DIR}:/app"' in script
    assert '--user "$RUN_USER"' in script
    assert '--security-opt seccomp=unconfined' in script
    assert 'mkdir -p "${PROJECT_DIR}/logs"' in script
    assert 'exec_python_health()' in script and 'docker exec --user "$RUN_USER"' in script
    # 不单独挂 .env：配置随整个项目目录进入容器
    assert "--env-file" not in script
    # build 模式只换 tag，不改启动参数
    assert 'IMAGE_TAG="$BUILD_IMAGE_TAG"' in script
