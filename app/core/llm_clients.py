from app.core.config import config
from app.services.base_llm_service import BaseLLMService

intention_llm_client = BaseLLMService(
    base_url=config.INT_LLM.BASE_URL,
    model=config.INT_LLM.MODEL_NAME,
    api_key=config.INT_LLM.API_KEY,
    temperature=config.INT_LLM.TEMPERATURE,
)
answer_llm_client = BaseLLMService(
    base_url=config.ANS_LLM.BASE_URL,
    model=config.ANS_LLM.MODEL_NAME,
    api_key=config.ANS_LLM.API_KEY,
    temperature=config.ANS_LLM.TEMPERATURE,
)
