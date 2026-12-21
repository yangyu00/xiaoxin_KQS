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
    "RUN_MODE": "PROD",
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


def test_exec_llm_is_an_alias_of_ans_llm():
    """答案生成与 Executor Agent 共用同一模型端点，不再有独立 EXEC_LLM_* 键组。"""
    cfg = Settings(FULL_ENV)
    assert cfg.EXEC_LLM is cfg.ANS_LLM
    assert cfg.EXEC_LLM.model_name == "answer-model"
    # 校验只按两组端点报缺项
    cfg_without = Settings({k: v for k, v in FULL_ENV.items()
                            if not k.startswith("ANS_LLM_")})
    assert any("ANS_LLM" in p for p in cfg_without.validate())
    assert not any("EXEC_LLM" in p for p in cfg_without.validate())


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


def test_llm_infrastructure_defaults():
    cfg = Settings(FULL_ENV)
    call = cfg.LLM_CALL
    assert (call.rpm, call.tpm) == (0, 0)
    assert call.cache_enabled is True and call.cache_ttl == 300.0
    assert call.cache_max_entries == 512
    assert call.content_retries == 1
    assert call.cb_failure_threshold == 5
    assert call.cb_recovery_timeout == 30.0
    assert call.cb_half_open_max == 1
    assert call.structured_prompt_hint is True
    assert cfg.INT_LLM.has_fallback is False
    assert cfg.ANS_LLM.has_fallback is False


def test_llm_infrastructure_overrides_and_fallback_group():
    cfg = Settings({
        **FULL_ENV,
        "LLM_RPM": "60",
        "LLM_TPM": "10000",
        "LLM_CACHE_ENABLED": "false",
        "LLM_CONTENT_RETRIES": "3",
        "LLM_CB_FAILURE_THRESHOLD": "7",
        "LLM_STRUCTURED_PROMPT_HINT": "off",
        "INT_LLM_FALLBACK_BASE_URL": "http://localhost:2/v1",
        "INT_LLM_FALLBACK_API_KEY": "fb-key",
        "INT_LLM_FALLBACK_MODEL_NAME": "fb-model",
        "ANS_LLM_FALLBACK_BASE_URL": "http://localhost:3/v1",
    })
    call = cfg.LLM_CALL
    assert (call.rpm, call.tpm) == (60, 10000)
    assert call.cache_enabled is False
    assert call.content_retries == 3
    assert call.cb_failure_threshold == 7
    assert call.structured_prompt_hint is False
    assert cfg.INT_LLM.has_fallback is True
    assert cfg.INT_LLM.fallback_group().model_name == "fb-model"
    assert cfg.INT_LLM.fallback_group().api_key == "fb-key"
    # 配置不全的备用端点不启用，也不阻断启动
    assert cfg.ANS_LLM.fallback_partial is True
    assert cfg.ANS_LLM.has_fallback is False
    assert cfg.validate() == []



def test_self_host_placeholder_is_rendered():
    """占位符按注入的 SELF_HOST 展开；MINIO_HOST 是写死的固定地址，不受其影响。"""
    cfg = Settings({
        **FULL_ENV,
        "SELF_HOST": "134.84.27.39",
        "REDIS_HOST": "${SELF_HOST}",
        "MINIO_HOST": "134.84.27.98",
        "RAG_SERVICE_URL": "http://${SELF_HOST}:33333/x",
        "DOC2MD_URL": "http://${SELF_HOST}:23345/api/v1/convert",
    })
    assert cfg.REDIS.host == "134.84.27.39"
    assert cfg.MINIO.host == "134.84.27.98"
    assert cfg.RAG_SERVICE_URL == "http://134.84.27.39:33333/x"
    assert cfg.DOC2MD_URL == "http://134.84.27.39:23345/api/v1/convert"
    assert cfg.validate() == []


def test_minio_host_must_be_literal():
    """MINIO_HOST 不得写成 ${SELF_HOST}：它是外部固定上游，不随部署机变化。"""
    cfg = Settings({**FULL_ENV, "SELF_HOST": "134.84.27.39", "MINIO_HOST": "${SELF_HOST}"})
    # _render 仍会照常展开占位符，因此校验必须看原始 env 值
    assert cfg.MINIO.host == "134.84.27.39"
    problems = cfg.validate()
    assert any("MINIO_HOST" in p and "SELF_HOST" in p for p in problems)


def test_minio_host_empty_fails_fast():
    cfg = Settings({**FULL_ENV, "MINIO_HOST": ""})
    assert any("MINIO_HOST" in p for p in cfg.validate())


def test_unresolved_self_host_fails_fast():
    """SELF_HOST 未注入时，启动期 validate() 明确报错，不产生坏 URL。"""
    unresolved = Settings({**FULL_ENV, "RAG_SERVICE_URL": "http://${SELF_HOST}:33333/x"})
    assert any("SELF_HOST" in p and "RAG_SERVICE_URL" in p for p in unresolved.validate())

    empty = Settings({**FULL_ENV, "REDIS_HOST": ""})
    assert any("SELF_HOST" in p for p in empty.validate())


def test_plain_ip_values_stay_unchanged():
    cfg = Settings({**FULL_ENV, "REDIS_HOST": "134.84.27.37"})
    assert cfg.REDIS.host == "134.84.27.37"
    assert cfg.validate() == []
