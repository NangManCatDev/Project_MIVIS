"""
발화 결정 엔진 모듈
중앙화된 발화 결정권, 단일 큐, 3단계 판단 (ALLOW/DENY/DEFER)
"""
import logging
import threading
import queue
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Set, Callable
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
    # 최종 결과를 한 번 알려 줄 곳 (전했는가, 사유). 큐에 넣었다고 전해진 게 아니다 — 대화 중이면 DEFER 를
    # 거듭하다 버려지고, 모드가 막으면 DENY 된다. 예약 작업이 이걸로 '실제로 알렸을 때만' 기록한다(감사).
    on_done: Optional[Callable[[bool, str], None]] = None

    def finish(self, delivered: bool, reason: str = "") -> None:
        cb, self.on_done = self.on_done, None       # 한 번만
        if cb is not None:
            try:
                cb(delivered, reason)
            except Exception as e:
                logger.debug("발화 결과 콜백 실패(%s): %s", self.dedupe_key, e)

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

        # 판정 집계 (설계서 §15.3 — "선제발화 발생률 / DENY 사유 분포").
        # 이게 없으면 게이트가 과도한지 아무도 모른다. 실제로 intention 발화는 기본
        # 모드에서 100% DENY 였는데 그 사실이 로그에 debug 로만 남아 보이지 않았다.
        self.decision_counts: Dict[str, int] = {}
        self.last_decisions: List[Dict[str, Any]] = []      # 최근 20건(꼬리)
        self._stats_lock = threading.Lock()

        logger.info("발화 결정 엔진 초기화 완료")

    def _record(self, request: "UtteranceRequest", result: str, reason: str = "") -> None:
        """판정 하나를 집계한다. 실패해도 발화 경로를 막지 않는다."""
        key = "%s:%s%s" % (request.trigger_type, result, (":" + reason) if reason else "")
        try:
            with self._stats_lock:
                self.decision_counts[key] = self.decision_counts.get(key, 0) + 1
                self.last_decisions.append({
                    "at": datetime.now().isoformat(timespec="seconds"),
                    "trigger": request.trigger_type,
                    "result": result,
                    "reason": reason,
                    "dedupe_key": request.dedupe_key,
                })
                del self.last_decisions[:-20]
        except Exception:
            pass

    def decision_stats(self) -> Dict[str, Any]:
        """BDI 탭이 읽는 요약 (§15.3). 게이트가 과도한지 눈에 보이게 한다."""
        with self._stats_lock:
            counts = dict(self.decision_counts)
            recent = list(self.last_decisions)
        allowed = sum(v for k, v in counts.items() if ":ALLOW" in k)
        denied = sum(v for k, v in counts.items() if ":DENY" in k)
        deferred = sum(v for k, v in counts.items() if ":DEFER" in k)
        return {
            "counts": counts,
            "allowed": allowed, "denied": denied, "deferred": deferred,
            "allow_rate": (round(allowed / (allowed + denied), 3)
                           if (allowed + denied) else None),
            "recent": recent,
        }
    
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
            request.finish(False, "expired")
            return

        # 중복 키 확인
        if request.dedupe_key in self.processed_keys:
            logger.debug(f"중복 요청 무시: {request.dedupe_key}")
            request.finish(False, "duplicate")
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
            request.finish(False, "expired")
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
            ok = self._execute_utterance(request)
            self.processed_keys.add(request.dedupe_key)
            self._record(request, "ALLOW")
            request.finish(ok, "" if ok else "execute_failed")

        elif decision.result == UtteranceDecisionResult.DENY:
            # 폐기. **debug 가 아니라 info** 다 — intention 발화가 기본 모드에서
            # 100% 거부되고 있었는데 그 사실이 debug 에 묻혀 아무도 못 봤다.
            logger.info("발화 요청 폐기: %s, reason=%s",
                        request.dedupe_key, decision.reason)
            self.processed_keys.add(request.dedupe_key)
            self._record(request, "DENY", decision.reason or "")
            request.finish(False, decision.reason or "denied")

        elif decision.result == UtteranceDecisionResult.DEFER:
            # 지연
            if request.retry_count >= self.max_retry_count:
                logger.info(
                    f"[TTL_EXPIRED] dedupe_key={request.dedupe_key}, "
                    f"reason=max_retries_exceeded, retry_count={request.retry_count}"
                )
                self.processed_keys.add(request.dedupe_key)
                self._record(request, "DENY", "max_retries_exceeded")
                request.finish(False, "max_retries_exceeded")
            else:
                request.deferred_until = decision.deferred_until
                request.defer_reason = decision.reason
                self._record(request, "DEFER", decision.reason or "")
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
    
    def _execute_utterance(self, request: UtteranceRequest) -> bool:
        """
        실제 발화 실행 — 전했으면 True.

        주의: 이 메서드는 소비자 루프에서만 호출되어야 함
        """
        if not self.on_utterance_callback:
            logger.warning("발화 콜백이 설정되지 않았습니다.")
            return False

        try:
            # 발화 메시지 생성 (컨텍스트에서)
            message = request.context.get("message", "")
            if not message:
                logger.warning(f"발화 메시지가 없습니다: {request.dedupe_key}")
                return False
            
            # 콜백 호출
            self.on_utterance_callback(request, message)
            
            # 쿨다운 시작
            self.last_utterance_time = datetime.now()
            
            # 상태 추적기에 AI 발화 기록 — **그 요청의 대화**에(멀티세션). 앞에 떠 있는 탭으로 기록하던 동안,
            # A 의 작업 완료 알림이 화면·history 는 A 에, DB 는 그때 보던 B 에 들어가 재시작 때 B 문맥에 섞였다.
            # 대화가 안 정해진 요청(시간대 인사 등)만 활성 탭으로.
            _cid = (getattr(request, "context", {}) or {}).get("conversation_id")
            if not _cid:
                try:
                    _cid = self.active_cid_getter() if self.active_cid_getter else None
                except Exception:
                    _cid = None
            if _cid:
                self.state_tracker.track_ai_message(_cid, message)
            
            logger.info(f"발화 실행 완료: {request.dedupe_key}")
            return True

        except Exception as e:
            logger.error(f"발화 실행 오류: {e}", exc_info=True)
            return False
    
    def _cleanup_expired_requests(self):
        """TTL 만료된 요청 정리"""
        # 큐에서 만료된 요청 제거는 소비자 루프에서 처리
        # 여기서는 processed_keys 정리 (오래된 키 제거)
        # 간단한 구현: processed_keys는 메모리 제한이 있으므로
        # 일정 시간 후 자동으로 정리되도록 할 수 있지만,
        # 현재는 세션 동안 유지하는 것으로 충분


