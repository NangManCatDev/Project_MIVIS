"""
이벤트 기반 트리거 모듈
캘린더 일정 알림, 시간대별 인사 등
"""
import logging
import threading
from typing import Optional, Dict, Any
from datetime import datetime
import time

from .utterance_decision_engine import UtteranceDecisionEngine, UtteranceRequest
from .utterance_helpers import generate_calendar_dedupe_key, generate_greeting_dedupe_key
from .conversation_state_tracker import ConversationStateTracker

logger = logging.getLogger(__name__)


class EventBasedTrigger:
    """이벤트 기반 트리거"""
    
    def __init__(
        self,
        config: Dict[str, Any],
        calendar_service: Optional[Any] = None,
        decision_engine: Optional[UtteranceDecisionEngine] = None,
        state_tracker: Optional[ConversationStateTracker] = None
    ):
        """
        Args:
            config: 설정 딕셔너리
            calendar_service: 캘린더 서비스 (선택적)
            decision_engine: 발화 결정 엔진
            state_tracker: 대화 상태 추적기
        """
        self.config = config
        self.calendar_service = calendar_service
        # 아침 브리핑을 한 날(YYYY-MM-DD). 그날 오전 인사는 건너뛴다 — 브리핑이 이미 인사다
        # ('좋은 아침입니다' 가 브리핑 뒤에 또 나오면 같은 말을 두 번 하는 셈이다). app 이 넣는다.
        self.briefed_on: Optional[str] = None
        self.decision_engine = decision_engine
        self.state_tracker = state_tracker
        
        proactive_config = config.get("proactive", {})
        events_config = proactive_config.get("events", {})
        
        # 둘 중 하나라도 켜져 있으면 돈다 — calendar_alerts 만 보던 동안 일정 알림을 끄면 시간대 인사도 같이 꺼졌다.
        self.enabled = proactive_config.get("enabled", True) and (
            events_config.get("calendar_alerts", True) or events_config.get("time_based_greetings", True))
        self.calendar_alerts_enabled = events_config.get("calendar_alerts", True)
        self.calendar_alert_minutes_before = events_config.get("calendar_alert_minutes_before", 30)
        self.time_based_greetings_enabled = events_config.get("time_based_greetings", True)
        self.greeting_times = events_config.get("greeting_times", ["09:00", "12:00", "18:00"])
        self.greeting_session_only = events_config.get("greeting_session_only", True)
        
        # 모니터링 스레드
        self.monitoring_thread: Optional[threading.Thread] = None
        self.running = False
        
        # 인사 처리 추적 (날짜별)
        self.greeting_sent_today: set = set()
        
        logger.info("이벤트 기반 트리거 초기화 완료")
    
    def start_monitoring(self):
        """이벤트 모니터링 시작"""
        if self.running:
            logger.warning("이벤트 모니터링이 이미 실행 중입니다.")
            return
        
        if not self.enabled:
            logger.info("이벤트 기반 트리거가 비활성화되어 있습니다.")
            return
        
        self.running = True
        self.monitoring_thread = threading.Thread(target=self._monitoring_loop, daemon=True)
        self.monitoring_thread.start()
        logger.info("이벤트 모니터링 시작")
    
    def stop_monitoring(self):
        """이벤트 모니터링 중지"""
        self.running = False
        if self.monitoring_thread:
            self.monitoring_thread.join(timeout=2.0)
        logger.info("이벤트 모니터링 중지")
    
    def _monitoring_loop(self):
        """모니터링 루프 (백그라운드 스레드)"""
        while self.running:
            try:
                # 캘린더 이벤트 확인
                if self.calendar_alerts_enabled:
                    self.check_calendar_events()
                
                # 시간대별 인사 확인
                if self.time_based_greetings_enabled:
                    self.check_time_based_greeting()
                
                # 1분마다 확인
                time.sleep(60)
                
            except Exception as e:
                logger.error(f"이벤트 모니터링 루프 오류: {e}", exc_info=True)
                time.sleep(60)
    
    def check_calendar_events(self):
        """캘린더 일정 확인"""
        if not self.calendar_service or not self.decision_engine:
            return
        
        try:
            # 다가오는 일정 조회
            now = datetime.now()
            
            # 오늘 일정 가져오기
            today_events = self.calendar_service.get_today_events()
            
            for event in today_events:
                # 이벤트 시간 파싱
                event_time = self._parse_event_time(event)
                if not event_time:
                    continue
                
                # 알림 시간 범위 확인
                time_diff = (event_time - now).total_seconds() / 60  # 분
                if 0 <= time_diff <= self.calendar_alert_minutes_before:
                    # 알림 생성
                    self._create_calendar_alert(event, event_time)
        
        except Exception as e:
            logger.error(f"캘린더 이벤트 확인 실패: {e}")
    
    def _parse_event_time(self, event: Dict[str, Any]) -> Optional[datetime]:
        """이벤트 시간 파싱"""
        try:
            start = event.get('start', {})
            if 'dateTime' in start:
                event_time = datetime.fromisoformat(start['dateTime'].replace('Z', '+00:00'))
                if event_time.tzinfo:
                    event_time = event_time.astimezone()
                return event_time.replace(tzinfo=None)  # naive datetime으로 변환
            elif 'date' in start:
                event_time = datetime.fromisoformat(start['date'])
                return event_time
        except Exception as e:
            logger.debug(f"이벤트 시간 파싱 실패: {e}")
        return None
    
    def _create_calendar_alert(self, event: Dict[str, Any], event_time: datetime):
        """캘린더 알림 생성"""
        event_id = event.get('id', 'unknown')
        dedupe_key = generate_calendar_dedupe_key(event_id)
        
        # 이미 처리된 이벤트인지 확인
        if not self.decision_engine:
            return
        
        # 이벤트 정보 추출
        summary = event.get('summary', '일정')
        location = event.get('location', '')
        
        # 알림 메시지 생성
        time_str = event_time.strftime("%H:%M")
        message = f"{time_str}에 '{summary}' 일정이 있습니다."
        if location:
            message += f" 장소: {location}"
        
        # 우선순위 결정 (중요한 일정은 high)
        priority = "high" if event.get('importance', 'normal') == 'high' else "normal"
        
        # UtteranceRequest 생성
        request = UtteranceRequest(
            trigger_type="event",
            priority=priority,
            dedupe_key=dedupe_key,
            ttl_seconds=3600,  # 1시간
            context={
                "message": message,
                "event": event,
                "event_time": event_time.isoformat()
            }
        )
        
        # 발화 요청
        self.decision_engine.request_utterance(request)
        logger.info(f"캘린더 알림 생성: {dedupe_key}")
    
    def check_time_based_greeting(self):
        """시간대별 인사 확인"""
        if not self.decision_engine:
            return
        
        # 세션 시작 전용 확인
        if self.greeting_session_only:
            if not self.state_tracker:
                return

            # 현재 세션 시작 시간 이후의 발화 이력만 확인
            session_start = self.state_tracker.get_session_start_time()
            recent_activities = self.state_tracker.get_recent_activity(minutes=1440)  # 최대 24시간
            session_has_activity = any(
                event["timestamp"] >= session_start
                for event in recent_activities
                if session_start and event["event_type"] in ("user_message", "ai_message")
            )

            if session_has_activity:
                # 이번 세션에서 이미 대화가 시작됨: 인사 안 함
                return
        
        # 현재 시간 확인
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        
        # 각 인사 시간대 확인
        for greeting_time_str in self.greeting_times:
            greeting_key = f"{today_str}:{greeting_time_str}"
            
            # 이미 오늘 보낸 인사인지 확인
            if greeting_key in self.greeting_sent_today:
                continue
            if self.briefed_on == today_str and greeting_time_str < "12:00":
                self.greeting_sent_today.add(greeting_key)
                continue
            
            # 시간 확인 (정확히 맞추지 않고, 시간대 내에 있으면)
            greeting_hour, greeting_minute = map(int, greeting_time_str.split(":"))
            greeting_datetime = now.replace(hour=greeting_hour, minute=greeting_minute, second=0, microsecond=0)
            
            # 현재 시간이 인사 시간대 내에 있는지 (5분 범위)
            time_diff = abs((now - greeting_datetime).total_seconds() / 60)
            if time_diff <= 5:
                # 인사 생성
                self._create_greeting(greeting_time_str)
                self.greeting_sent_today.add(greeting_key)
    
    def _create_greeting(self, time_slot: str):
        """인사 생성"""
        now = datetime.now()
        hour = now.hour
        
        # 시간대별 인사 메시지
        if 5 <= hour < 12:
            greeting = "좋은 아침입니다."
        elif 12 <= hour < 18:
            greeting = "좋은 오후입니다."
        else:
            greeting = "좋은 저녁입니다."
        
        dedupe_key = generate_greeting_dedupe_key(time_slot)
        
        # UtteranceRequest 생성
        request = UtteranceRequest(
            trigger_type="event",
            priority="normal",
            dedupe_key=dedupe_key,
            ttl_seconds=3600,  # 1시간
            context={
                "message": greeting,
                "time_slot": time_slot
            }
        )
        
        # 발화 요청
        if self.decision_engine:
            self.decision_engine.request_utterance(request)
            logger.info(f"인사 생성: {dedupe_key}")


