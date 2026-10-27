"""
후속 질문 분석기 모듈
목적 달성 기준 판단, TTL 지원
"""
import logging
from typing import Optional, Dict, Any
from datetime import datetime, timedelta

from .utterance_decision_engine import UtteranceRequest
from .utterance_helpers import generate_followup_dedupe_key
from ..llm.prompt_manager import PromptManager

logger = logging.getLogger(__name__)


class FollowupAnalyzer:
    """후속 질문 분석기"""
    
    def __init__(self, config: Dict[str, Any], llm_client=None, prompt_manager: Optional[PromptManager] = None):
        """
        Args:
            config: 설정 딕셔너리
            llm_client: LLM 클라이언트 또는 그것을 돌려주는 함수(선택적, 규칙 기반 우선).
                함수를 주면 설정 저장으로 클라이언트가 바뀌어도 새 것을 쓴다.
            prompt_manager: 프롬프트 관리자
        """
        self.config = config
        self.llm_client = llm_client
        self.prompt_manager = prompt_manager or PromptManager()
        
        proactive_config = config.get("proactive", {})
        followup_config = proactive_config.get("followup", {})
        self.enabled = proactive_config.get("enabled", True) and followup_config.get("enabled", True)
        self.use_llm_analysis = followup_config.get("use_llm_analysis", False)
        self.max_followup_length = followup_config.get("max_followup_length", 50)
        self.ttl_minutes = followup_config.get("ttl_minutes", 5)
        
        # 종료 신호 키워드
        self.termination_keywords = [
            "됐어", "고마워", "이제 알겠어", "알겠어", "알았어",
            "괜찮아", "괜찮습니다", "필요 없어", "필요 없습니다",
            "그만", "그만해", "끝", "종료"
        ]
        
        logger.info("후속 질문 분석기 초기화 완료")
    
    def should_generate_followup(
        self,
        user_message: str,
        ai_response: str,
        conversation_history: list
    ) -> Optional[UtteranceRequest]:
        """
        후속 질문 필요성 판단
        
        Args:
            user_message: 사용자 메시지
            ai_response: AI 응답
            conversation_history: 대화 기록
        
        Returns:
            UtteranceRequest if 후속 질문 필요, None otherwise
        """
        if not self.enabled:
            return None
        
        # 1. 사용자 명시적 종료 신호 확인
        if self.check_user_termination_signal(user_message):
            logger.debug("사용자 종료 신호 감지: 후속 질문 생성 안 함")
            return None
        
        # 2. 목적 달성 여부 확인
        goal_achieved = self.check_goal_achievement(user_message, ai_response)
        if goal_achieved:
            logger.debug("목적 달성 완료: 후속 질문 생성 안 함")
            return None
        
        # 3. 명확한 다음 행동 제시 여부 확인
        action_clear = self.check_action_clarity(ai_response)
        if action_clear:
            logger.debug("명확한 다음 행동 제시됨: 후속 질문 생성 안 함")
            return None
        
        # 4. 후속 질문 가치 판단
        has_followup_value = self._check_followup_value(user_message, ai_response)
        if not has_followup_value:
            logger.debug("후속 질문 가치 없음: 생성 안 함")
            return None
        
        # 5. 후속 질문 생성
        return self._create_followup_request(user_message, ai_response, conversation_history)
    
    def check_user_termination_signal(self, user_message: str) -> bool:
        """명시적 종료 신호 확인"""
        message_lower = user_message.lower()
        for keyword in self.termination_keywords:
            if keyword in message_lower:
                return True
        return False
    
    def check_goal_achievement(self, user_message: str, ai_response: str) -> bool:
        """
        목적 달성 여부 확인

        종결형 판단 기준:
        - 작업 완료 표현이 명시적으로 있음
        - 마지막 문장에 질문이 없음
        """
        # 작업 완료를 명시하는 표현만 사용 (일반 어미 "입니다" 등은 제외)
        completion_indicators = [
            "완료되었습니다", "완료했습니다",
            "설정되었습니다", "설정했습니다",
            "처리되었습니다", "처리했습니다",
            "저장되었습니다", "저장했습니다",
            "삭제되었습니다", "삭제했습니다",
            "전송되었습니다", "전송했습니다",
        ]

        for indicator in completion_indicators:
            if indicator in ai_response:
                # 마지막 30자에 질문이 없으면 완전 종결
                if "?" not in ai_response[-30:]:
                    return True

        return False

    def check_action_clarity(self, ai_response: str) -> bool:
        """
        명확한 다음 행동 제시 여부 확인

        단계별 지시나 구체적 방법이 제시된 경우 → 사용자가 스스로 진행 가능
        선택지 제시는 여기에 해당하지 않음 (미결 상태이므로 followup 가치 있음)
        """
        # 단계별 안내가 명확히 제시된 경우
        step_indicators = [
            "1단계", "2단계", "1. ", "2. ", "첫째", "둘째",
            "다음 단계로", "아래 순서로", "다음과 같이 진행"
        ]

        for indicator in step_indicators:
            if indicator in ai_response:
                # 마지막 30자에 질문이 없으면 명확한 지시로 판단
                if "?" not in ai_response[-30:]:
                    return True

        return False
    
    def _check_followup_value(self, user_message: str, ai_response: str) -> bool:
        """
        후속 질문 가치 판단
        
        가치가 있는 경우:
        - 선택지가 남아 있음
        - 결정이 보류됨
        - 위험/부작용/대안이 존재
        """
        response_lower = ai_response.lower()
        
        # 선택지/결정 관련 키워드
        decision_keywords = [
            "선택", "결정", "보류", "고려", "검토",
            "위험", "부작용", "대안", "대체"
        ]
        
        for keyword in decision_keywords:
            if keyword in response_lower:
                return True
        
        return False
    
    def _create_followup_request(
        self,
        user_message: str,
        ai_response: str,
        conversation_history: list
    ) -> UtteranceRequest:
        """후속 질문 요청 생성"""
        # dedupe_key 생성 (의미 단위)
        # 사용자 메시지의 핵심 주제 추출 (간단한 버전)
        topic = self._extract_topic(user_message)
        dedupe_key = generate_followup_dedupe_key("decision", topic)
        
        # TTL 계산
        ttl_seconds = self.ttl_minutes * 60
        
        # 후속 질문 생성 (규칙 기반 또는 LLM)
        followup_message = self._generate_followup_message(user_message, ai_response, conversation_history)
        
        if not followup_message:
            return None
        
        # 컨텍스트 구성
        context = {
            "message": followup_message,
            "user_message": user_message,
            "ai_response": ai_response,
            "conversation_history": conversation_history[-3:] if conversation_history else []  # 최근 3개만
        }
        
        return UtteranceRequest(
            trigger_type="followup",
            priority="normal",
            dedupe_key=dedupe_key,
            ttl_seconds=ttl_seconds,
            context=context
        )
    
    def _extract_topic(self, message: str) -> str:
        """메시지에서 핵심 주제 추출 (간단한 버전)"""
        # 실제로는 더 정교한 추출이 필요하지만, 간단하게 구현
        # 키워드 기반 또는 첫 20자
        if len(message) <= 20:
            return message.replace(" ", "_")
        return message[:20].replace(" ", "_")
    
    def _generate_followup_message(
        self,
        user_message: str,
        ai_response: str,
        conversation_history: list
    ) -> Optional[str]:
        """후속 질문 메시지 생성"""
        if self.use_llm_analysis and self._client():
            # LLM 사용 (비용 고려하여 선택적)
            return self._generate_followup_with_llm(user_message, ai_response, conversation_history)
        else:
            # 규칙 기반 (기본)
            return self._generate_followup_rule_based(user_message, ai_response)
    
    def _client(self):
        c = self.llm_client
        return c() if callable(c) and not hasattr(c, "complete") else c

    def _generate_followup_rule_based(self, user_message: str, ai_response: str) -> Optional[str]:
        """규칙 기반 후속 질문 생성"""
        # 간단한 템플릿 기반
        # 실제로는 더 정교한 로직 필요
        
        # 선택지가 있는 경우
        if "선택" in ai_response or "중 하나" in ai_response:
            return "지금 결정하시면 다음 단계가 쉬워집니다."
        
        # 결정이 보류된 경우
        if "보류" in ai_response or "고려" in ai_response:
            return "추가 정보가 필요하시면 알려주세요."
        
        # 기본: 진행 촉진 메시지
        return "다음 단계로 진행할까요?"
    
    def _generate_followup_with_llm(
        self,
        user_message: str,
        ai_response: str,
        conversation_history: list
    ) -> Optional[str]:
        """LLM을 사용한 후속 질문 생성"""
        try:
            # FOLLOWUP_PROMPT 로드
            prompt_name = self.config.get("llm", {}).get("system_prompt", "default")
            followup_prompt = self.prompt_manager.load_followup_prompt(prompt_name)
            
            if not followup_prompt:
                # 기본 프롬프트
                followup_prompt = """당신은 AI 비서입니다. 사용자의 질문에 대한 응답 후, 진행을 촉진하는 짧은 후속 메시지를 생성하세요.
한 문장, 최대 20자 이내로 작성하세요.
"대화 연장"이 아닌 "진행 촉진" 목적입니다.
질문보다는 제안 형태로 작성하세요."""
            
            # LLM 호출
            user_prompt = f"사용자: {user_message}\n\nAI: {ai_response}\n\n위 대화 후 진행을 촉진하는 짧은 메시지를 생성하세요."
            
            # 1회성 complete — 예전엔 공유 클라이언트의 system_prompt 를 잠시 바꿔치기하고 chat() 을
            # 불러, 동시에 도는 턴(통화 등)이 후속질문 프롬프트로 답했고, chat() 은 도구를 범위·승인
            # 게이트 없이 열어 두었다(감사). complete 는 기록·도구 없이 한 번만 부른다.
            response = (self._client().complete(followup_prompt, user_prompt, max_tokens=80) or "").strip()
            if response:
                # 길이 제한
                if len(response) > self.max_followup_length:
                    response = response[:self.max_followup_length] + "..."
                return response
            # 미지원 제공자('' 반환)는 규칙 기반으로
            return self._generate_followup_rule_based(user_message, ai_response)
        except Exception as e:
            logger.error(f"LLM 후속 질문 생성 실패: {e}")
            # 폴백: 규칙 기반
            return self._generate_followup_rule_based(user_message, ai_response)

