"""配置层测试：分组不可变、类型解析正确、缺密钥时明确报错而非使用默认值。"""
from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from app.core.settings import GBaseSettings, LLMSettings, MinIOSettings, RedisSettings, Settings

FULL_ENV = {
    "INT_LLM_BASE_URL": "http://localhost:1/v1",
    "INT_LLM_API_KEY": "int-key",
    "INT_LLM_MODEL_NAME": "intent-model",
    "ANS_LLM_BASE_URL": "http://localhost:1/v1",
    "ANS_LLM_API_KEY": "ans-key",
    "ANS_LLM_MODEL_NAME": "answer-model",
    "MINIO_ACCESS_KEY": "minio-key",
    "MINIO_SECRET_KEY": "minio-secret",
    "GBASE_USER": "gbase-user",
    "GBASE_PASSWORD": "gbase-pass",
}


def test_groups_are_typed_and_immutable():
    cfg = Settings(FULL_ENV)
    assert isinstance(cfg.INT_LLM, LLMSettings)
    assert isinstance(cfg.ANS_LLM, LLMSettings)
    assert isinstance(cfg.REDIS, RedisSettings)
    assert isinstance(cfg.MINIO, MinIOSettings)
    assert isinstance(cfg.GBASE, GBaseSettings)

    with pytest.raises(FrozenInstanceError):
        cfg.INT_LLM.model_name = "changed"


def test_full_config_passes_validation():
    assert Settings(FULL_ENV).validate() == []


def test_missing_secrets_are_reported_never_defaulted():
    cfg = Settings({})
    assert cfg.MINIO.access_key == ""
    assert cfg.MINIO.secret_key == ""
    assert cfg.GBASE.password == ""

    problems = cfg.validate()
    assert any("INT_LLM" in p for p in problems)
    assert any("MINIO" in p for p in problems)
    assert any("GBASE" in p for p in problems)


def test_scalar_parsing():
    cfg = Settings({
        **FULL_ENV,
        "MINIO_SECURE": "TRUE",
        "API_PORT": "9000",
        "WARMUP_ON_STARTUP": "false",
    })
    assert cfg.MINIO.secure is True
    assert cfg.API_PORT == 9000
    assert cfg.WARMUP_ON_STARTUP is False


def test_missing_required_key_raises_instead_of_silent_none():
    plain = Settings({})

    class StrictSettings(Settings):
        def must_exist(self) -> str:
            return self._str("THIS_KEY_DOES_NOT_EXIST")

    with pytest.raises(KeyError):
        StrictSettings({}).must_exist()
    assert plain.API_HOST == "0.0.0.0"


def test_llm_call_config_defaults_and_overrides():
    """调用策略非必填，缺失走代码默认值；显式配置时按类型解析。"""
    cfg = Settings(FULL_ENV)
    assert cfg.LLM_CALL.timeout == 60.0
    assert cfg.LLM_CALL.stream_read_timeout == 60.0
    assert cfg.LLM_CALL.max_retries == 2
    assert cfg.LLM_CALL.max_tokens is None
    assert cfg.validate() == []

    custom = Settings({
        **FULL_ENV,
        "LLM_TIMEOUT": "12.5",
        "LLM_MAX_RETRIES": "4",
        "LLM_MAX_TOKENS": "2048",
    })
    assert custom.LLM_CALL.timeout == 12.5
    assert custom.LLM_CALL.max_retries == 4
    assert custom.LLM_CALL.max_tokens == 2048
