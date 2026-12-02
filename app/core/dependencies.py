from app.core.llm_clients import intention_llm_client, answer_llm_client

from app.services.skip_connection_service import SkipConnectionService
from app.services.stuff_matched_qa_service import StuffMatchedQAService
from app.services.rule_match_service import RuleMatchService
from app.services.preprocess_query_service import PreprocessQueryService
from app.services.attachment_data_extract_service import AttachmentDataExtractService
from app.services.rag_service import RAGService
from app.services.retrieved_add_service import RetrievedAddService
from app.services.candidate_add_service import CandidateAddService
from app.services.candidate_selection_service import CandidateSelectionService
from app.services.get_similar_qa_service import GetSimilarQAService
from app.services.qa_matching_service import QAMatchingService
from app.services.info_query_service import InfoQueryService
from app.services.redirection_service import RedirectionService
from app.services.answer_generation_service import AnswerGenerationService
from app.services.attachment_judge_service import AttachmentJudgeService
from app.services.troubleshoot_service import TroubleshootService
from app.services.multiAPI_service import MultiAPIService

# 创建单例服务实例
skip_connection_service = SkipConnectionService()
stuff_matched_qa_service = StuffMatchedQAService()
rule_match_service = RuleMatchService()

preprocess_service = PreprocessQueryService(intention_llm_client)
attachment_data_extract_service = AttachmentDataExtractService()
rag_service = RAGService()

retrieved_add_service =RetrievedAddService()
candidate_add_service = CandidateAddService()
candidate_sel_service = CandidateSelectionService(intention_llm_client)
get_similar_qa_service = GetSimilarQAService()

qa_matching_service = QAMatchingService(intention_llm_client)

info_query_service = InfoQueryService(intention_llm_client)

redirection_service = RedirectionService()
answer_gen_service = AnswerGenerationService(answer_llm_client)
attachment_judge_service = AttachmentJudgeService(intention_llm_client)
troubleshoot_service = TroubleshootService()
multi_api_service = MultiAPIService()
