"""
발화 결정 엔진 모듈
중앙화된 발화 결정권, 단일 큐, 3단계 판단 (ALLOW/DENY/DEFER)
"""
import logging
import threading
import queue
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, Set
from datetime import datetime, timedelta
import time

from .conversation_state_tracker import ConversationStateTracker
from .user_mode import UserModeManager

logger = logging.getLogger(__name__)


class UtteranceDecisionResult(Enum):
    """발화 결정 결과"""
    ALLOW = "allow"  # 지금 발화
    DENY = "deny"  # 완전 폐기
    DEFER = "defer"  # 나중에 재시도


@dataclass
class DecisionResult:
    """발화 결정 결과"""
    result: UtteranceDecisionResult
    deferred_until: Optional[datetime] = None
    reason: Optional[str] = None


@dataclass
class UtteranceRequest:
    """발화 요청"""
    trigger_type: str  # event / followup / system
    priority: str  # low / normal / high
    dedupe_key: str  # 중복 방지 키
    ttl_seconds: int  # 생존 시간
    context: Dict[str, Any]  # 발화 컨텍스트
    created_at: datetime = field(default_factory=datetime.now)
    deferred_until: Optional[datetime] = None
    defer_reason: Optional[str] = None
    retry_count: int = 0  # 재시도 횟수
    
    def is_expired(self) -> bool:
        """TTL 만료 여부 확인"""
        age = (datetime.now() - self.created_at).total_seconds()
        return age > self.ttl_seconds
    
    def age_seconds(self) -> float:
        """요청 생성 후 경과 시간 (초)"""
        return (datetime.now() - self.created_at).total_seconds()


class UtteranceDecisionEngine:
    """발화 결정 엔진"""
    
    def __init__(
        self,
        config: Dict[str, Any],
        state_tracker: ConversationStateTracker,
        user_mode_manager: UserModeManager,
        on_utterance_callback: Optional[callable] = None,
        active_cid_getter: Optional[callable] = None
    ):
        """
        Args:
            config: 설정 딕셔너리
            state_tracker: 대화 상태 추적기
            user_mode_manager: 사용자 모드 관리자
            on_utterance_callback: 발화 실행 콜백 함수 (request, message) -> None
            active_cid_getter: 현재 활성 대화 id 를 주는 콜백(멀티세션; None 이면 글로벌)
        """
        self.config = config
        self.state_tracker = state_tracker
        self.user_mode_manager = user_mode_manager
        self.on_utterance_callback = on_utterance_callback
        self.active_cid_getter = active_cid_getter
        
        # 발화 큐
        self.request_queue: queue.Queue = queue.Queue()
        
        # 처리된 dedupe_key 추적 (중복 방지)
        self.processed_keys: Set[str] = set()
        
        # 쿨다운 상태
        self.last_utterance_time: Optional[datetime] = None
        self.cooldown_seconds: int = config.get("proactive", {}).get(
            "silence_conditions", {}
        ).get("min_ai_silence_seconds", 30)
        
        # 소비자 루프 제어
        self.consumer_thread: Optional[threading.Thread] = None
        self.running = False
        
        # 설정
        proactive_config = config.get("proactive", {})
        silence_config = proactive_config.get("silence_conditions", {})
        self.min_user_silence_minutes = silence_config.get("min_user_silence_minutes", 3)
        self.max_recent_turns = silence_config.get("max_recent_turns", 5)
        self.max_retry_count = proactive_config.get("queue", {}).get("max_retry_count", 3)
        self.cleanup_interval_seconds = proactive_config.get("queue", {}).get("cleanup_interval_seconds", 60)
        
        logger.info("발화 결정 엔진 초기화 완료")
    
    def start(self):
        """소비자 루프 시작"""
        if self.running:
            logger.warning("소비자 루프가 이미 실행 중입니다.")
            return
        
        self.running = True
        self.consumer_thread = threading.Thread(target=self._consumer_loop, daemon=True)
        self.consumer_thread.start()
        logger.info("발화 결정 엔진 소비자 루프 시작")
    
    def stop(self):
        """소비자 루프 중지"""
        self.running = False
        if self.consumer_thread:
            self.consumer_thread.join(timeout=2.0)
        logger.info("발화 결정 엔진 소비자 루프 중지")
    
    def request_utterance(self, request: UtteranceRequest):
        """
        발화 요청 (큐에 적재)
        
        Args:
            request: 발화 요청
        """
        # TTL 만료 확인
        if request.is_expired():
            logger.info(
                f"[TTL_EXPIRED] dedupe_key={request.dedupe_key}, "
                f"reason=expired_before_queue, age_seconds={request.age_seconds():.1f}"
            )
            return
        
        # 중복 키 확인
        if request.dedupe_key in self.processed_keys:
            logger.debug(f"중복 요청 무시: {request.dedupe_key}")
            return
        
        self.request_queue.put(request)
        logger.debug(f"발화 요청 큐에 적재: {request.dedupe_key}")
    
    def _consumer_loop(self):
        """단일 소비자 루프 (백그라운드 스레드)"""
        last_cleanup = datetime.now()
        
        while self.running:
            try:
                # 큐에서 요청 가져오기 (타임아웃 1초)
                try:
                    request = self.request_queue.get(timeout=1.0)
                except queue.Empty:
                    # 타임아웃: 정리 작업 수행
                    now = datetime.now()
                    if (now - last_cleanup).total_seconds() >= self.cleanup_interval_seconds:
                        self._cleanup_expired_requests()
                        last_cleanup = now
                    continue
                
                # 요청 처리
                self._process_request(request)
                
            except Exception as e:
                logger.error(f"소비자 루프 오류: {e}", exc_info=True)
    
    def _process_request(self, request: UtteranceRequest):
        """개별 요청 처리"""
        # TTL 만료 확인
        if request.is_expired():
            logger.info(
                f"[TTL_EXPIRED] dedupe_key={request.dedupe_key}, "
                f"reason=expired_in_queue, age_seconds={request.age_seconds():.1f}"
            )
            return
        
        # DEFER된 요청: 시간 확인
        if request.deferred_until:
            if datetime.now() < request.deferred_until:
                # 아직 시간이 안 됨: 잠시 대기 후 다시 큐에 넣기 (CPU 낭비 방지)
                wait_seconds = min(
                    (request.deferred_until - datetime.now()).total_seconds(),
                    5.0  # 최대 5초 대기
                )
                if wait_seconds > 0:
                    time.sleep(wait_seconds)
                self.request_queue.put(request)
                return
            # 재시도: 상태 재검증을 위해 컨텍스트 갱신
            logger.debug(f"DEFER 재시도: {request.dedupe_key}")
            request.retry_count += 1
        
        # 발화 결정
        decision = self._decide(request)
        
        if decision.result == UtteranceDecisionResult.ALLOW:
            # 발화 실행
            self._execute_utterance(request)
            self.processed_keys.add(request.dedupe_key)
            
        elif decision.result == UtteranceDecisionResult.DENY:
            # 폐기
            logger.debug(f"발화 요청 폐기: {request.dedupe_key}, reason={decision.reason}")
            self.processed_keys.add(request.dedupe_key)
            
        elif decision.result == UtteranceDecisionResult.DEFER:
            # 지연
            if request.retry_count >= self.max_retry_count:
                logger.info(
                    f"[TTL_EXPIRED] dedupe_key={request.dedupe_key}, "
                    f"reason=max_retries_exceeded, retry_count={request.retry_count}"
                )
                self.processed_keys.add(request.dedupe_key)
            else:
                request.deferred_until = decision.deferred_until
                request.defer_reason = decision.reason
                # 다시 큐에 넣기
                self.request_queue.put(request)
                logger.debug(
                    f"발화 요청 지연: {request.dedupe_key}, "
                    f"until={decision.deferred_until}, reason={decision.reason}"
                )
    
    def _decide(self, request: UtteranceRequest) -> DecisionResult:
        """
        발화 결정 (3단계)
        
        Args:
            request: 발화 요청
        
        Returns:
            DecisionResult
        """
        # 1. TTL 만료 확인
        if request.is_expired():
            return DecisionResult(
                result=UtteranceDecisionResult.DENY,
                reason="ttl_expired"
            )
        
        # 2. 사용자 모드 확인
        if not self._check_user_mode(request):
            return DecisionResult(
                result=UtteranceDecisionResult.DENY,
                reason="user_mode_blocked"
            )
        
        # 3. 침묵 조건 검사
        silence_check = self._check_silence_conditions()
        if not silence_check["allowed"]:
            # DEFER: 나중에 재시도
            return DecisionResult(
                result=UtteranceDecisionResult.DEFER,
                deferred_until=silence_check.get("defer_until"),
                reason=silence_check.get("reason", "silence_condition")
            )
        
        # 4. 쿨다운 검사
        cooldown_check = self._check_cooldown()
        if not cooldown_check["allowed"]:
            # high priority는 쿨다운 예외
            if request.priority != "high":
                return DecisionResult(
                    result=UtteranceDecisionResult.DEFER,
                    deferred_until=cooldown_check.get("defer_until"),
                    reason="cooldown"
                )
        
        # 5. 중복 키 확인
        if request.dedupe_key in self.processed_keys:
            return DecisionResult(
                result=UtteranceDecisionResult.DENY,
                reason="duplicate_key"
            )
        
        # 6. 모두 통과 → ALLOW
        return DecisionResult(result=UtteranceDecisionResult.ALLOW)
    
    def _check_user_mode(self, request: UtteranceRequest) -> bool:
        """사용자 모드 검사"""
        return self.user_mode_manager.should_allow_utterance(
            request.priority,
            request.trigger_type
        )
    
    def _check_silence_conditions(self) -> Dict[str, Any]:
        """
        침묵 조건 검사
        
        Returns:
            {"allowed": bool, "defer_until": Optional[datetime], "reason": Optional[str]}
        """
        now = datetime.now()
        
        # 최근 사용자 발화 시간 확인
        last_user_time = self.state_tracker.get_last_user_utterance_time()
        if last_user_time:
            minutes_since_user = (now - last_user_time).total_seconds() / 60
            if minutes_since_user < self.min_user_silence_minutes:
                defer_until = last_user_time + timedelta(minutes=self.min_user_silence_minutes)
                return {
                    "allowed": False,
                    "defer_until": defer_until,
                    "reason": f"recent_user_utterance_{minutes_since_user:.1f}min"
                }
        
        # 최근 대화 턴 수 확인
        turn_count = self.state_tracker.get_conversation_turn_count(
            minutes=self.min_user_silence_minutes
        )
        if turn_count >= self.max_recent_turns:
            # 조금 후 재시도 (1분 후)
            defer_until = now + timedelta(minutes=1)
            return {
                "allowed": False,
                "defer_until": defer_until,
                "reason": f"too_many_turns_{turn_count}"
            }
        
        return {"allowed": True}
    
    def _check_cooldown(self) -> Dict[str, Any]:
        """
        쿨다운 검사
        
        Returns:
            {"allowed": bool, "defer_until": Optional[datetime]}
        """
        if self.last_utterance_time is None:
            return {"allowed": True}
        
        now = datetime.now()
        seconds_since_utterance = (now - self.last_utterance_time).total_seconds()
        
        if seconds_since_utterance < self.cooldown_seconds:
            defer_until = self.last_utterance_time + timedelta(seconds=self.cooldown_seconds)
            return {
                "allowed": False,
                "defer_until": defer_until
            }
        
        return {"allowed": True}
    
    def _execute_utterance(self, request: UtteranceRequest):
        """
        실제 발화 실행
        
        주의: 이 메서드는 소비자 루프에서만 호출되어야 함
        """
        if not self.on_utterance_callback:
            logger.warning("발화 콜백이 설정되지 않았습니다.")
            return
        
        try:
            # 발화 메시지 생성 (컨텍스트에서)
            message = request.context.get("message", "")
            if not message:
                logger.warning(f"발화 메시지가 없습니다: {request.dedupe_key}")
                return
            
            # 콜백 호출
            self.on_utterance_callback(request, message)
            
            # 쿨다운 시작
            self.last_utterance_time = datetime.now()
            
            # 상태 추적기에 AI 발화 기록 — 활성 세션에 귀속(멀티세션)
            try:
                _cid = self.active_cid_getter() if self.active_cid_getter else None
            except Exception:
                _cid = None
            if _cid:
                self.state_tracker.track_ai_message(_cid, message)
            
            logger.info(f"발화 실행 완료: {request.dedupe_key}")
            
        except Exception as e:
            logger.error(f"발화 실행 오류: {e}", exc_info=True)
    
    def _cleanup_expired_requests(self):
        """TTL 만료된 요청 정리"""
        # 큐에서 만료된 요청 제거는 소비자 루프에서 처리
        # 여기서는 processed_keys 정리 (오래된 키 제거)
        # 간단한 구현: processed_keys는 메모리 제한이 있으므로
        # 일정 시간 후 자동으로 정리되도록 할 수 있지만,
        # 현재는 세션 동안 유지하는 것으로 충분


