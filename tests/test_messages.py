"""话术与源码凭据回归测试：兜底话术单点定义，且 app 源码中不出现 `LEAKED_SECRETS` 中列出的凭据字面量。"""
from __future__ import annotations

from pathlib import Path

from app.core import messages

APP_DIR = Path(__file__).resolve().parents[1] / "app"

# 用于断言排除的凭据字面量（不得写回源码）
LEAKED_SECRETS = (
    "Pass1wd@EFB",
    "Busiopera#2025",
    "LMYwskj2026",
    "134.84.27.38",
    "134.85.16.139",
    "134.84.22.224",
)


def test_fallback_texts_are_single_sourced():
    assert messages.OUT_OF_SCOPE.startswith("非常抱歉")
    assert messages.OUT_OF_SCOPE.count("非常抱歉") == 1
    assert messages.OUT_OF_SCOPE.endswith("。")
    assert messages.NO_MATCH.startswith("对不起")
    assert messages.ATTACHMENT_FAILED != messages.OUT_OF_SCOPE


def test_no_duplicated_fallback_literals_in_business_code():
    offenders = []
    for path in APP_DIR.rglob("*.py"):
        if path.name == "messages.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "非常抱歉" in line or "对不起，未在数据库中" in line:
                offenders.append(f"{path}:{number}")
    assert offenders == [], f"仍有逐字复制的兜底文案：{offenders}"


def test_no_plaintext_credentials_in_source():
    for path in APP_DIR.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for secret in LEAKED_SECRETS:
            assert secret not in text, f"{path} 仍残留原仓库明文凭据"
