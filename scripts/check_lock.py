#!/usr/bin/env python3
"""离线校验「pyproject.toml 声明」与「锁文件」是否一致。

纯标准库实现（Python >= 3.11 的 tomllib + 轻量版本比较），不依赖网络与
第三方包，可在 CI、构建前、pre-commit 中直接运行。

校验项：
1. 每条 [project].dependencies / [project.optional-dependencies].dev 声明的包
   都能在对应锁文件中找到，且锁定版本满足声明的上下界；
2. 锁文件每个包条目都带 sha256 hash（保证 --require-hashes 安装可用）；
3. requirements-dev.lock.txt 与 requirements.lock.txt 的公共包版本完全一致；
4. 生产锁不混入 dev 专用包。

用法：python scripts/check_lock.py
"""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
RUNTIME_LOCK = ROOT / "requirements.lock.txt"
DEV_LOCK = ROOT / "requirements-dev.lock.txt"

# name==version \ 后跟若干 --hash=sha256:... 行
_REQ_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)\s*\\?\s*$")
_HASH_LINE = re.compile(r"^\s*--hash=sha256:([0-9a-fA-F]{64})\s*\\?\s*$")
_SPEC = re.compile(r"^(>=|<=|==|!=|~=|>|<)\s*([0-9][0-9A-Za-z.+-]*)$")


def _version_tuple(text: str) -> tuple[int, ...]:
    """把 '1.2.3' / '0.29.0' 这类版本转成可比较的数字元组。"""
    parts: list[int] = []
    for chunk in re.split(r"[.\-+]", text):
        if chunk.isdigit():
            parts.append(int(chunk))
        else:
            # 预发布 / 本地版本后缀不再细分，遇到即停止
            break
    return tuple(parts)


def _compare(a: str, b: str) -> int:
    va, vb = _version_tuple(a), _version_tuple(b)
    width = max(len(va), len(vb))
    va += (0,) * (width - len(va))
    vb += (0,) * (width - len(vb))
    return (va > vb) - (va < vb)


def _satisfies(version: str, specifiers: str) -> bool:
    """支持本项目使用的 >= / < / <= / > / == / != 组合（逗号分隔，AND 关系）。"""
    for raw in specifiers.split(","):
        raw = raw.strip()
        if not raw:
            continue
        m = _SPEC.match(raw)
        if not m:
            raise ValueError(f"不支持的版本约束写法: {raw!r}")
        op, target = m.group(1), m.group(2)
        cmp = _compare(version, target)
        ok = {
            ">=": cmp >= 0,
            "<=": cmp <= 0,
            ">": cmp > 0,
            "<": cmp < 0,
            "==": cmp == 0,
            "!=": cmp != 0,
            "~=": cmp >= 0 and _version_tuple(version)[:1] == _version_tuple(target)[:1],
        }[op]
        if not ok:
            return False
    return True


def _name(text: str) -> str:
    return re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", text.strip()).group(0).lower().replace("_", "-")


def _parse_lock(path: Path) -> dict[str, str]:
    """返回 {包名: 版本}，并顺带校验每个条目都有 sha256 hash。"""
    if not path.exists():
        raise FileNotFoundError(f"缺少锁文件：{path}")
    locked: dict[str, str] = {}
    current: str | None = None
    has_hash = False
    errors: list[str] = []

    def flush() -> None:
        nonlocal current, has_hash
        if current is not None and not has_hash:
            errors.append(f"{path.name}: {current} 缺少 sha256 hash")
        current, has_hash = None, False

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _REQ_LINE.match(line)
        if m:
            flush()
            current = _name(m.group(1))
            if current in locked:
                errors.append(f"{path.name}: 包 {current} 重复出现")
            locked[current] = m.group(2)
            continue
        if _HASH_LINE.match(line):
            has_hash = True
    flush()

    if errors:
        raise ValueError("\n".join(errors))
    return locked


def main() -> int:
    with PYPROJECT.open("rb") as f:
        project = tomllib.load(f)
    declared = list(project["project"]["dependencies"])
    dev_declared = list(project["project"]["optional-dependencies"]["dev"])

    runtime = _parse_lock(RUNTIME_LOCK)
    dev = _parse_lock(DEV_LOCK)
    problems: list[str] = []

    for label, declarations, lock, lock_name in (
        ("runtime", declared, runtime, RUNTIME_LOCK.name),
        ("dev", dev_declared, dev, DEV_LOCK.name),
    ):
        for raw in declarations:
            name = _name(raw)
            # 取出 '<' / '>' / '=' / '!' / '~' 开始的约束串
            m = re.search(r"([<>!=~].*)$", raw.strip())
            specifiers = m.group(1) if m else ""
            if name not in lock:
                problems.append(f"[{label}] {name} 未出现在 {lock_name}")
                continue
            version = lock[name]
            try:
                if not _satisfies(version, specifiers):
                    problems.append(
                        f"[{label}] {name}=={version} 不满足 pyproject.toml 的 '{specifiers}'"
                    )
            except ValueError as exc:
                problems.append(f"[{label}] {name}: {exc}")

    for name, version in runtime.items():
        if name in dev and dev[name] != version:
            problems.append(
                f"两份锁文件版本漂移：{name} 生产={version} 开发={dev[name]}"
            )

    dev_only = {_name(r) for r in dev_declared}
    for name in dev_only & set(runtime):
        problems.append(f"dev 专用包 {name} 混入了生产锁 {RUNTIME_LOCK.name}")

    if problems:
        print("锁文件校验失败：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("\n请执行 ./scripts/relock.sh 重新生成锁文件后提交。", file=sys.stderr)
        return 1

    print(
        f"锁文件校验通过：生产 {len(runtime)} 包 / 开发 {len(dev)} 包，"
        f"声明 {len(declared)} 项运行时依赖 + {len(dev_declared)} 项开发依赖，"
        "均带 sha256 hash 且版本一致。"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
