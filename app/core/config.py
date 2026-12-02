import os
from pathlib import Path
from dotenv import load_dotenv

# 获取当前 config.py 所在目录的父目录（即项目根目录）
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# 显式加载项目根目录下的 .env 文件
env_path = BASE_DIR / ".env"
load_dotenv(dotenv_path=env_path)


class INTLLMConfig:
    MODEL_NAME = os.getenv("INT_LLM_MODEL_NAME")
    API_KEY = os.getenv("INT_LLM_API_KEY")
    BASE_URL = os.getenv("INT_LLM_BASE_URL")
    TEMPERATURE = float(os.getenv("INT_LLM_TEMPERATURE", 0.1))


class ANSLLMConfig:
    MODEL_NAME = os.getenv("ANS_LLM_MODEL_NAME")
    API_KEY = os.getenv("ANS_LLM_API_KEY")
    BASE_URL = os.getenv("ANS_LLM_BASE_URL")
    TEMPERATURE = float(os.getenv("ANS_LLM_TEMPERATURE", 0.1))


class RedisConfig:
    """Redis 配置类"""
    HOST = os.getenv("REDIS_HOST", "localhost")
    PORT = int(os.getenv("REDIS_PORT", 6379))
    DB = int(os.getenv("REDIS_DB", 0))
    PASSWORD = os.getenv("REDIS_PASSWORD", None)
    # 连接池配置
    MAX_CONNECTIONS = int(os.getenv("REDIS_MAX_CONNECTIONS", 10))
    # 默认过期时间（秒）
    DEFAULT_EXPIRE_SECONDS = int(os.getenv("REDIS_DEFAULT_EXPIRE", 1800))


class MinIOConfig:
    """MinIO 配置类"""
    HOST = os.getenv("MINIO_HOST", "134.84.22.224")
    PORT = int(os.getenv("MINIO_PORT", 19000))
    ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "lmy")
    SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "LMYwskj2026")
    SECURE = False if os.getenv("MINIO_SECURE", "FALSE") == "FALSE" else True


class Config:
    INT_LLM: INTLLMConfig = INTLLMConfig()
    ANS_LLM: ANSLLMConfig = ANSLLMConfig()
    REDIS: RedisConfig = RedisConfig()
    MINIO: MinIOConfig = MinIOConfig()

    # API配置
    API_HOST = os.getenv("API_HOST", "0.0.0.0")
    API_PORT = int(os.getenv("API_PORT", 23333))
    API_OP_MODE = os.getenv("API_OP_MODE", "prod")
    API_LLM_LOG = int(os.getenv("API_LLM_LOG", 0))

    # 服务端点
    RAG_SERVICE_URL = os.getenv("RAG_SERVICE_URL", "http://localhost:8001")
    QUERY_KNOWLEDGE_BY_IDS_URL = os.getenv("QUERY_KNOWLEDGE_BY_IDS_URL", "http://localhost:8001")
    ZC_USER_INFO_API_URL = os.getenv("ZC_USER_INFO_API_URL", "http://localhost:8002")
    PROD_USER_INFO_API_URL = os.getenv("PROD_USER_INFO_API_URL", "http://localhost:8003")
    BILL_USER_INFO_API_URL = os.getenv("BILL_USER_INFO_API_URL", "http://localhost:8004")
    INFO_QUERY_TIMEOUT = int(os.getenv("INFO_QUERY_TIMEOUT", 300))
    TROUBLESHOOT_SERVICE_URL = os.getenv("TROUBLESHOOT_SERVICE_URL", "http://localhost:8005")
    TROUBLESHOOT_DB_URL = os.getenv("TROUBLESHOOT_DB_URL", "http://localhost:8005")
    MULTIAPI_SERVICE_URL = os.getenv("MULTIAPI_SERVICE_URL", "http://localhost:8005")
    API_CODE_EXTEND_URL = os.getenv("API_CODE_EXTEND_URL", "http://localhost:8005")
    HISTORY_LOG_URL = os.getenv("HISTORY_LOG_URL", "http://localhost:8005")
    KEYWORDS_URL = os.getenv("KEYWORDS_URL", "http://localhost:8005")
    KNOWLEDGE_IDS_BY_KEYWORD_URL = os.getenv("KNOWLEDGE_IDS_BY_KEYWORD_URL", "http://localhost:8005")

    # 图片、文件解析API
    VLM2MD_URL = os.getenv("VLM2MD_URL", "http://134.84.22.224:23345/api/vLM/getContentMd")
    FILE2MD_URL = os.getenv("FILE2MD_URL", "http://134.84.22.224:23346/convert/upload")

    # 阈值配置
    CONFIDENCE_THRESHOLD = float(os.getenv("CONFIDENCE_THRESHOLD", 0.8))


config = Config()
