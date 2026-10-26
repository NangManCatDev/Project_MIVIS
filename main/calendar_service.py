"""
캘린더 서비스 모듈
일정 캐싱, 주기적 업데이트, 일정 포맷팅
"""
import logging
import threading
import time
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta, timezone

from .calendar_client import GoogleCalendarClient

logger = logging.getLogger(__name__)


class CalendarService:
    """캘린더 서비스 (캐싱 및 관리)"""
    
    def __init__(self, credentials_file: str = "credentials.json", 
                 token_file: str = "token.json",
                 update_interval_minutes: int = 5,
                 auth=None):
        """
        Args:
            credentials_file: 구글 OAuth 인증 정보 파일 경로
            token_file: 저장된 토큰 파일 경로
            update_interval_minutes: 자동 업데이트 주기 (분)
            auth: 공용 GoogleAuth — 할 일과 **같은 동의**를 나눠 쓴다(§5.4)
        """
        self.client = GoogleCalendarClient(credentials_file, token_file, auth=auth)
        self.update_interval = update_interval_minutes * 60  # 초 단위로 변환
        self.events_cache: List[Dict[str, Any]] = []
        self.last_update: Optional[datetime] = None
        # 마지막 조회 실패 사유(사람이 읽는 문장). None 이면 정상.
        # 빈 캐시만으로는 '일정이 없다' 와 '못 읽었다' 를 구분할 수 없어서 따로 든다.
        self.last_error: Optional[str] = None
        self.update_thread: Optional[threading.Thread] = None
        self.running = False
        self.lock = threading.Lock()
    
    def initialize(self) -> bool:
        """캘린더 서비스 초기화"""
        if not self.client.initialize():
            logger.error("캘린더 클라이언트 초기화 실패")
            return False
        
        # 초기 일정 로드
        self.update_events()
        logger.info("캘린더 서비스 초기화 완료")
        return True
    
    def start_auto_update(self):
        """자동 업데이트 스레드 시작"""
        if self.running:
            logger.warning("자동 업데이트가 이미 실행 중입니다.")
            return
        
        self.running = True
        self.update_thread = threading.Thread(target=self._update_loop, daemon=True)
        self.update_thread.start()
        logger.info(f"캘린더 자동 업데이트 시작 (주기: {self.update_interval // 60}분)")
    
    def stop_auto_update(self):
        """자동 업데이트 스레드 중지"""
        self.running = False
        if self.update_thread:
            self.update_thread.join(timeout=2.0)
        logger.info("캘린더 자동 업데이트 중지")
    
    def _update_loop(self):
        """자동 업데이트 루프"""
        while self.running:
            try:
                time.sleep(self.update_interval)
                if self.running:
                    self.update_events()
            except Exception as e:
                logger.error(f"자동 업데이트 중 오류: {e}")
    
    def update_events(self) -> bool:
        """일정 업데이트"""
        try:
            events = self.client.get_all_events()
            with self.lock:
                self.events_cache = events
                self.last_update = datetime.now()
            logger.info(f"일정 업데이트 완료: {len(events)}개")
            # 클라이언트가 예외를 삼키고 []를 돌려주므로 여기 except 로는 못 잡는다.
            # 사유는 클라이언트가 들고 있다 — 그대로 물려받는다.
            self.last_error = getattr(self.client, "last_error", None)
            return self.last_error is None
        except Exception as e:
            logger.error(f"일정 업데이트 실패: {e}")
            # ⚠ 사유를 버리면 안 된다. 여기서 삼키면 캐시가 빈 채로 남고, 화면과 LLM 은
            #   그걸 "일정이 없다" 로 읽는다 — 실제로 Calendar API 가 꺼져 있는데도
            #   "가장 가까운 예정 일정은 현재 없습니다" 라고 답하고 있었다.
            try:
                from .tasks_client import explain_api_error
                self.last_error = explain_api_error(
                    e, api_label="Google Calendar API", scope_hint="calendar",
                    fallback="일정을 가져오지 못했습니다")
            except Exception:
                self.last_error = "일정을 가져오지 못했습니다"
            return False
    
    def get_events(self, time_min: Optional[datetime] = None,
                   time_max: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """
        캐시된 일정 조회 (필터링)
        
        Args:
            time_min: 조회 시작 시간
            time_max: 조회 종료 시간
        
        Returns:
            필터링된 이벤트 리스트
        """
        with self.lock:
            events = self.events_cache.copy()
        
        if time_min is None and time_max is None:
            return events
        
        # 시간대 없는 값은 **로컬 시각**이다 — 호출부(get_events_by_range·transport)는 모두 로컬 시각을 그냥 넘긴다.
        # 예전엔 UTC 로 보고 바꿔서 KST 에선 조회 창이 9시간 밀렸다: '내일 일정'에서 08:30·14:00 이 빠지고
        # 다음날 07:00 이 끼었고, 길찾기의 '직전 일정 장소'는 늘 비었다(감사 실측). naive.astimezone() = 로컬로 해석.
        if time_min is not None:
            time_min = time_min.astimezone()
        if time_max is not None:
            time_max = time_max.astimezone()

        def _bound(d):
            try:
                if 'dateTime' in d:
                    return datetime.fromisoformat(d['dateTime'].replace('Z', '+00:00')).astimezone()
                if 'date' in d:
                    # 종일 일정 — 그 날짜의 **로컬** 자정(UTC 자정으로 보면 KST 09:00 이 된다)
                    return datetime.fromisoformat(d['date']).astimezone()
            except Exception:
                return None
            return None

        filtered = []
        for event in events:
            start = _bound(event.get('start', {}) or {})
            if start is None:
                continue
            end = _bound(event.get('end', {}) or {}) or start
            # [start, end) 가 조회 창과 **겹치면** 넣는다 — 시작 시각만 보면 진행 중인 일정·여러 날짜 일정이
            # 오늘에서 빠진다. 길이 0 인 일정은 시작 시각이 창 안이면.
            if time_max is not None and start > time_max:
                continue
            if time_min is not None:
                if end > start:
                    if end <= time_min:
                        continue
                elif start < time_min:
                    continue
            
            filtered.append(event)
        
        return filtered
    
    def get_today_events(self) -> List[Dict[str, Any]]:
        """오늘 일정 조회"""
        now = datetime.now(timezone.utc).astimezone()
        time_min = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=now.tzinfo)
        time_max = datetime(now.year, now.month, now.day, 23, 59, 59, tzinfo=now.tzinfo)
        return self.get_events(time_min, time_max)
    
    def get_week_events(self) -> List[Dict[str, Any]]:
        """이번 주 일정 조회"""
        now = datetime.now(timezone.utc).astimezone()
        # 이번 주 월요일
        days_since_monday = now.weekday()
        monday = now - timedelta(days=days_since_monday)
        time_min = datetime(monday.year, monday.month, monday.day, 0, 0, 0, tzinfo=now.tzinfo)
        # 이번 주 일요일
        sunday = monday + timedelta(days=6)
        time_max = datetime(sunday.year, sunday.month, sunday.day, 23, 59, 59, tzinfo=now.tzinfo)
        return self.get_events(time_min, time_max)
    
    def get_month_events(self) -> List[Dict[str, Any]]:
        """이번 달 일정 조회"""
        now = datetime.now(timezone.utc).astimezone()
        time_min = datetime(now.year, now.month, 1, 0, 0, 0, tzinfo=now.tzinfo)
        # 다음 달 1일
        if now.month == 12:
            time_max = datetime(now.year + 1, 1, 1, 0, 0, 0, tzinfo=now.tzinfo) - timedelta(seconds=1)
        else:
            time_max = datetime(now.year, now.month + 1, 1, 0, 0, 0, tzinfo=now.tzinfo) - timedelta(seconds=1)
        return self.get_events(time_min, time_max)

    def get_upcoming_events(self, n: int = 5) -> List[Dict[str, Any]]:
        """현재 시간 이후 가장 가까운 n개의 예정된 일정 조회"""
        now = datetime.now(timezone.utc).astimezone()
        with self.lock:
            events = self.events_cache.copy()

        upcoming = []
        for event in events:
            start = event.get('start', {})
            event_time = None
            if 'dateTime' in start:
                try:
                    event_time = datetime.fromisoformat(
                        start['dateTime'].replace('Z', '+00:00')).astimezone()
                except Exception:
                    pass
            elif 'date' in start:
                try:
                    event_time = datetime.fromisoformat(
                        start['date']).replace(tzinfo=timezone.utc).astimezone()
                except Exception:
                    pass
            if event_time and event_time >= now:
                upcoming.append((event_time, event))

        upcoming.sort(key=lambda x: x[0])
        return [e for _, e in upcoming[:n]]

    def format_events_for_llm(self, events: Optional[List[Dict[str, Any]]] = None,
                              include_all: bool = False) -> str:
        """
        일정을 LLM이 이해하기 쉬운 형태로 포맷팅
        
        Args:
            events: 포맷팅할 이벤트 리스트 (None이면 캐시된 전체 이벤트)
            include_all: True면 모든 일정, False면 오늘/이번 주 일정만
        
        Returns:
            포맷팅된 일정 문자열
        """
        if events is None:
            if include_all:
                with self.lock:
                    events = self.events_cache.copy()
            else:
                # 오늘과 이번 주 일정만
                today_events = self.get_today_events()
                week_events = self.get_week_events()
                # 중복 제거
                seen_ids = set()
                events = []
                for event in today_events + week_events:
                    event_id = event.get('id')
                    if event_id and event_id not in seen_ids:
                        events.append(event)
                        seen_ids.add(event_id)
        
        if not events:
            return "등록된 일정이 없습니다."
        
        # 날짜별로 그룹화
        events_by_date: Dict[str, List[Dict[str, Any]]] = {}
        
        for event in events:
            start = event.get('start', {})
            date_key = "날짜 미정"
            
            if 'dateTime' in start:
                try:
                    event_dt = datetime.fromisoformat(start['dateTime'].replace('Z', '+00:00'))
                    date_key = event_dt.strftime('%Y년 %m월 %d일')
                except:
                    pass
            elif 'date' in start:
                try:
                    event_dt = datetime.fromisoformat(start['date'])
                    date_key = event_dt.strftime('%Y년 %m월 %d일')
                except:
                    pass
            
            if date_key not in events_by_date:
                events_by_date[date_key] = []
            events_by_date[date_key].append(event)
        
        # 포맷팅
        result = "=== 일정 정보 ===\n"
        for date_key in sorted(events_by_date.keys()):
            result += f"\n[{date_key}]\n"
            for event in events_by_date[date_key]:
                formatted = self.client.format_event(event)
                result += formatted + "\n"
        
        if self.last_update:
            result += f"\n(마지막 업데이트: {self.last_update.strftime('%Y-%m-%d %H:%M:%S')})"
        
        return result
    
    def get_events_summary(self) -> str:
        """일정 요약 정보 반환"""
        today_count = len(self.get_today_events())
        week_count = len(self.get_week_events())
        total_count = len(self.events_cache) if self.events_cache else 0
        
        summary = f"캘린더 일정: 오늘 {today_count}개, 이번 주 {week_count}개"
        if total_count > 0:
            summary += f", 전체 {total_count}개"
        
        return summary

