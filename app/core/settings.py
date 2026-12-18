"""应用配置的唯一读取点。

业务代码只依赖 ``settings`` 视图，不直接调用 ``os.getenv``，也不得内嵌任何凭据。"""
from __future__ import annotations

import os
import re
import warnings
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Mapping

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env", override=False)

_MISSING = object()
_TRUTHY = {"1", "true", "yes", "on", "y"}

# 本机地址占位符：.env 中写 ${SELF_HOST}，由部署环境注入实际 IP。
# python-dotenv 会先插值一次；这里再解析一遍，兼容 --env-file / os.environ
# 直接注入字面量 ${SELF_HOST} 的场景。
# MINIO_HOST 属外部固定上游、随包写死实际 IP，不随部署机变化，因此不列入。
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SELF_HOST_URL_FIELDS = (
    "RAG_SERVICE_URL", "QUERY_KNOWLEDGE_BY_IDS_URL",
    "API_CODE_EXTEND_URL", "HISTORY_LOG_URL", "KEYWORDS_URL",
    "KNOWLEDGE_IDS_BY_KEYWORD_URL", "DOC2MD_URL",
)
_SELF_HOST_HOST_FIELDS = ("REDIS",)
_RUN_MODES = ("DEV", "TEST", "PROD")


@dataclass(frozen=True, slots=True)
class LLMSettings:
    model_name: str
    api_key: str
    base_url: str
    temperature: float = 0.1
    # 备用端点可选：三项齐全才启用熔断切换，缺失不阻断启动
    fallback_model_name: str = ""
    fallback_api_key: str = ""
    fallback_base_url: str = ""

    @property
    def has_fallback(self) -> bool:
        return bool(self.fallback_base_url and self.fallback_api_key and self.fallback_model_name)

    @property
    def fallback_partial(self) -> bool:
        values = (self.fallback_base_url, self.fallback_api_key, self.fallback_model_name)
        return any(values) and not self.has_fallback

    def fallback_group(self) -> LLMSettings:
        return LLMSettings(
            model_name=self.fallback_model_name,
            api_key=self.fallback_api_key,
            base_url=self.fallback_base_url,
            temperature=self.temperature,
        )


@dataclass(frozen=True, slots=True)
class LLMCallSettings:
    """调用策略（非凭据）：超时、重试、配额、缓存、熔断，三类模型共用。"""

    timeout: float
    stream_read_timeout: float
    max_retries: int
    retry_backoff_base: float
    retry_backoff_max: float
    retry_jitter: float
    max_tokens: int | None
    rpm: int
    tpm: int
    rate_limit_max_wait: float
    cache_enabled: bool
    cache_ttl: float
    cache_max_entries: int
    content_retries: int
    cb_failure_threshold: int
    cb_recovery_timeout: float
    cb_half_open_max: int
    structured_prompt_hint: bool


@dataclass(frozen=True, slots=True)
class RedisSettings:
    host: str
    port: int
    db: int
    password: str | None
    max_connections: int
    default_expire_seconds: int


@dataclass(frozen=True, slots=True)
class MinIOSettings:
    host: str
    port: int
    access_key: str
    secret_key: str
    secure: bool


@dataclass(frozen=True, slots=True)
class GBaseSettings:
    host: str
    port: int
    user: str
    password: str
    db: str
    charset: str = "utf8mb4"


class Settings:
    """按领域分组的配置视图。所有默认值仅用于本地开发，生产值一律来自环境变量。"""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env: Mapping[str, str] = env if env is not None else os.environ

    def _get(self, key: str, default: Any = _MISSING) -> Any:
        value = self._env.get(key, default)
        if value is _MISSING:
            raise KeyError(f"缺少必需环境变量：{key}（可参考 .env.example）")
        return value

    def _render(self, value: str) -> str:
        """解析 ${VAR} 占位符；未解析的原样保留，由 validate() 在启动期报错。"""
        if "${" not in value:
            return value

        def repl(match: re.Match[str]) -> str:
            resolved = self._env.get(match.group(1))
            return resolved if resolved else match.group(0)

        return _PLACEHOLDER.sub(repl, value)

    def _str(self, key: str, default: Any = _MISSING) -> str:
        return self._render(str(self._get(key, default)))

    def _int(self, key: str, default: Any = _MISSING) -> int:
        return int(self._get(key, default))

    def _float(self, key: str, default: Any = _MISSING) -> float:
        return float(self._get(key, default))

    def _bool(self, key: str, default: Any = _MISSING) -> bool:
        return str(self._get(key, default)).strip().lower() in _TRUTHY

    # ---- 领域分组 ----
    @cached_property
    def INT_LLM(self) -> LLMSettings:
        return LLMSettings(
            model_name=self._str("INT_LLM_MODEL_NAME", ""),
            api_key=self._str("INT_LLM_API_KEY", ""),
            base_url=self._str("INT_LLM_BASE_URL", ""),
            temperature=self._float("INT_LLM_TEMPERATURE", 0.1),
            fallback_model_name=self._str("INT_LLM_FALLBACK_MODEL_NAME", ""),
            fallback_api_key=self._str("INT_LLM_FALLBACK_API_KEY", ""),
            fallback_base_url=self._str("INT_LLM_FALLBACK_BASE_URL", ""),
        )

    @cached_property
    def ANS_LLM(self) -> LLMSettings:
        return LLMSettings(
            model_name=self._str("ANS_LLM_MODEL_NAME", ""),
            api_key=self._str("ANS_LLM_API_KEY", ""),
            base_url=self._str("ANS_LLM_BASE_URL", ""),
            temperature=self._float("ANS_LLM_TEMPERATURE", 0.1),
            fallback_model_name=self._str("ANS_LLM_FALLBACK_MODEL_NAME", ""),
            fallback_api_key=self._str("ANS_LLM_FALLBACK_API_KEY", ""),
            fallback_base_url=self._str("ANS_LLM_FALLBACK_BASE_URL", ""),
        )

    @cached_property
    def EXEC_LLM(self) -> LLMSettings:
        """Executor Agent 专用端点；与 INT/ANS 共用同一份 LLM_CALL 策略与治理实例。"""
        return LLMSettings(
            model_name=self._str("EXEC_LLM_MODEL_NAME", ""),
            api_key=self._str("EXEC_LLM_API_KEY", ""),
            base_url=self._str("EXEC_LLM_BASE_URL", ""),
            temperature=self._float("EXEC_LLM_TEMPERATURE", 0.1),
            fallback_model_name=self._str("EXEC_LLM_FALLBACK_MODEL_NAME", ""),
            fallback_api_key=self._str("EXEC_LLM_FALLBACK_API_KEY", ""),
            fallback_base_url=self._str("EXEC_LLM_FALLBACK_BASE_URL", ""),
        )

    @cached_property
    def LLM_CALL(self) -> LLMCallSettings:
        return LLMCallSettings(
            timeout=self._float("LLM_TIMEOUT", 60.0),
            stream_read_timeout=self._float("LLM_STREAM_READ_TIMEOUT", 60.0),
            max_retries=max(0, self._int("LLM_MAX_RETRIES", 2)),
            retry_backoff_base=self._float("LLM_RETRY_BACKOFF_BASE", 0.5),
            retry_backoff_max=self._float("LLM_RETRY_BACKOFF_MAX", 8.0),
            retry_jitter=self._float("LLM_RETRY_JITTER", 0.25),
            # 0 表示不向端点下发 max_tokens 限制 / 不限配额
            max_tokens=self._int("LLM_MAX_TOKENS", 0) or None,
            rpm=max(0, self._int("LLM_RPM", 0)),
            tpm=max(0, self._int("LLM_TPM", 0)),
            rate_limit_max_wait=max(0.0, self._float("LLM_RATE_LIMIT_MAX_WAIT", 60.0)),
            cache_enabled=self._bool("LLM_CACHE_ENABLED", True),
            cache_ttl=self._float("LLM_CACHE_TTL", 300.0),
            cache_max_entries=max(1, self._int("LLM_CACHE_MAX_ENTRIES", 512)),
            content_retries=max(0, self._int("LLM_CONTENT_RETRIES", 1)),
            cb_failure_threshold=max(1, self._int("LLM_CB_FAILURE_THRESHOLD", 5)),
            cb_recovery_timeout=self._float("LLM_CB_RECOVERY_TIMEOUT", 30.0),
            cb_half_open_max=max(1, self._int("LLM_CB_HALF_OPEN_MAX", 1)),
            structured_prompt_hint=self._bool("LLM_STRUCTURED_PROMPT_HINT", True),
        )

    @cached_property
    def REDIS(self) -> RedisSettings:
        return RedisSettings(
            host=self._str("REDIS_HOST", "localhost"),
            port=self._int("REDIS_PORT", 6379),
            db=self._int("REDIS_DB", 0),
            password=self._str("REDIS_PASSWORD", "") or None,
            max_connections=self._int("REDIS_MAX_CONNECTIONS", 10),
            default_expire_seconds=self._int("REDIS_DEFAULT_EXPIRE", 1800),
        )

    @cached_property
    def MINIO(self) -> MinIOSettings:
        # 密钥不提供默认值；缺失由 validate() 明确报错。
        # host 是外部固定上游地址（随包写死 IP），不写 ${SELF_HOST}，不随部署机变化。
        return MinIOSettings(
            host=self._str("MINIO_HOST", "localhost"),
            port=self._int("MINIO_PORT", 9000),
            access_key=self._str("MINIO_ACCESS_KEY", ""),
            secret_key=self._str("MINIO_SECRET_KEY", ""),
            secure=self._bool("MINIO_SECURE", False),
        )

    @cached_property
    def GBASE(self) -> GBaseSettings:
        return GBaseSettings(
            host=self._str("GBASE_HOST", "localhost"),
            port=self._int("GBASE_PORT", 5258),
            user=self._str("GBASE_USER", ""),
            password=self._str("GBASE_PASSWORD", ""),
            db=self._str("GBASE_DB", "opera"),
        )

    # ---- 服务运行参数 ----
    @cached_property
    def API_HOST(self) -> str:
        return self._str("API_HOST", "0.0.0.0")

    @cached_property
    def API_PORT(self) -> int:
        return self._int("API_PORT", 23333)

    @cached_property
    def WARMUP_ON_STARTUP(self) -> bool:
        return self._bool("WARMUP_ON_STARTUP", True)

    @cached_property
    def RUN_MODE(self) -> str:
        """TEST 会给 Executor 系统提示追加工具调用分析语句；生产必须为 PROD。"""
        mode = self._str("RUN_MODE", "TEST").strip().upper()
        return mode if mode in _RUN_MODES else "TEST"

    # ---- 外部固定上游（不随部署机变化，不写 ${SELF_HOST}）----
    @cached_property
    def ZHICE_STAFF_NO(self) -> str:
        return self._str("ZHICE_STAFF_NO", "00000000")

    @cached_property
    def NK_BALANCE_BASE_URL(self) -> str:
        return self._str("NK_BALANCE_BASE_URL", "")

    @cached_property
    def NK_BALANCE_CLIENT_ID(self) -> str:
        return self._str("NK_BALANCE_CLIENT_ID", "")

    @cached_property
    def NK_BALANCE_CLIENT_SECRET(self) -> str:
        return self._str("NK_BALANCE_CLIENT_SECRET", "")

    @cached_property
    def NK_BAOYUEFEI_BASE_URL(self) -> str:
        return self._str("NK_BAOYUEFEI_BASE_URL", "")

    @cached_property
    def NK_BAOYUEFEI_CLIENT_ID(self) -> str:
        return self._str("NK_BAOYUEFEI_CLIENT_ID", "")

    @cached_property
    def NK_BAOYUEFEI_CLIENT_SECRET(self) -> str:
        return self._str("NK_BAOYUEFEI_CLIENT_SECRET", "")

    # ---- 外部服务端点 ----
    @cached_property
    def RAG_SERVICE_URL(self) -> str:
        return self._str("RAG_SERVICE_URL", "http://localhost:8001")

    @cached_property
    def QUERY_KNOWLEDGE_BY_IDS_URL(self) -> str:
        return self._str("QUERY_KNOWLEDGE_BY_IDS_URL", "http://localhost:8001")

    @cached_property
    def ZC_USER_INFO_API_URL(self) -> str:
        return self._str("ZC_USER_INFO_API_URL", "http://localhost:8002")

    @cached_property
    def INFO_QUERY_TIMEOUT(self) -> int:
        return self._int("INFO_QUERY_TIMEOUT", 300)

    @cached_property
    def API_CODE_EXTEND_URL(self) -> str:
        return self._str("API_CODE_EXTEND_URL", "http://localhost:8005")

    @cached_property
    def HISTORY_LOG_URL(self) -> str:
        return self._str("HISTORY_LOG_URL", "http://localhost:8005")

    @cached_property
    def KEYWORDS_URL(self) -> str:
        return self._str("KEYWORDS_URL", "http://localhost:8005")

    @cached_property
    def KNOWLEDGE_IDS_BY_KEYWORD_URL(self) -> str:
        return self._str("KNOWLEDGE_IDS_BY_KEYWORD_URL", "http://localhost:8005")

    @cached_property
    def DOC2MD_URL(self) -> str:
        """doc2md-api 单文件转换端点：POST multipart ``file``，取响应 ``markdown``。"""
        return self._str("DOC2MD_URL", "http://localhost:23345/api/v1/convert")

    @cached_property
    def DOC2MD_TIMEOUT(self) -> float:
        """调用 doc2md-api 的客户端总超时（秒）。"""
        return self._float("DOC2MD_TIMEOUT", 360.0)

    def validate(self) -> list[str]:
        """返回启动前缺失的配置项，由 lifespan 决定是否阻断。"""
        problems: list[str] = []
        for label, group in (
            ("INT_LLM", self.INT_LLM),
            ("ANS_LLM", self.ANS_LLM),
            ("EXEC_LLM", self.EXEC_LLM),
        ):
            if not group.base_url or not group.api_key or not group.model_name:
                problems.append(f"{label} 的 BASE_URL / API_KEY / MODEL_NAME 未配置完整")
        if self.RUN_MODE != "PROD":
            warnings.warn(
                f"RUN_MODE={self.RUN_MODE}：生产环境请置 PROD，否则 Executor 系统提示会带调试语句",
                RuntimeWarning,
                stacklevel=2,
            )
        if not self.MINIO.access_key or not self.MINIO.secret_key:
            problems.append("MINIO_ACCESS_KEY / MINIO_SECRET_KEY 未配置")
        if not self.GBASE.password or not self.GBASE.user:
            problems.append("GBASE_USER / GBASE_PASSWORD 未配置")
        # 本机地址占位符必须已解析（SELF_HOST 已注入），否则启动期阻断，
        # 避免请求期才暴露 http://:port/... 这类不可达地址。
        for name in _SELF_HOST_URL_FIELDS:
            value = getattr(self, name)
            if "${" in value or "://:" in value or not value.strip():
                problems.append(f"{name} 未解析：请注入 SELF_HOST（部署机 IP）")
        for name in _SELF_HOST_HOST_FIELDS:
            host = getattr(self, name).host
            if "${" in host or not host.strip():
                problems.append(f"{name}_HOST 未解析：请注入 SELF_HOST（部署机 IP）")
        # MINIO_HOST 属外部固定上游，随包写死实际 IP，不随部署机变化：
        # 不接受 ${SELF_HOST} 占位（覆盖 --env-file 注入字面量、_render 已展开的场景），
        # 也不允许空值，避免带病运行到请求期才暴露不可达地址。
        raw_minio_host = str(self._env.get("MINIO_HOST", "") or "")
        if "${" in raw_minio_host:
            problems.append(
                "MINIO_HOST 为固定地址，请填写实际 IP（不要写 ${SELF_HOST}：MinIO 不随部署机变化）"
            )
        elif not self.MINIO.host.strip():
            problems.append("MINIO_HOST 未配置：请填写 MinIO 的固定地址")
        return problems


settings = Settings()
