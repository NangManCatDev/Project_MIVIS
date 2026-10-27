"""
구글 캘린더 API 클라이언트 모듈
OAuth 2.0 인증 및 캘린더 API 통신
"""
import os
import logging
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)


# 자동 갱신이 받아 두는 범위(지난 N일 ~ 앞으로 M일). 이 밖은 캐시에 없다 — 묻는 쪽(get_events_by_range)이 밝힌다.
CACHE_PAST_DAYS = 60
CACHE_FUTURE_DAYS = 366


class GoogleCalendarClient:
    """구글 캘린더 API 클라이언트"""
    
    def __init__(self, credentials_file: str = "credentials.json", token_file: str = "token.json",
                 auth=None):
        """
        Args:
            credentials_file: 구글 OAuth 인증 정보 파일 경로
            token_file: 옛 평문 토큰 경로(있으면 암호화해 이전만 하고 더는 쓰지 않는다)
            auth: 공용 GoogleAuth. 캘린더와 할 일이 **같은 동의**를 나눠 쓰기 위해 주입한다.
        """
        self.credentials_file = Path(credentials_file)
        self.token_file = Path(token_file)
        self.service = None
        # 마지막 조회 실패 사유(사람이 읽는 문장). None 이면 정상.
        self.last_error = None
        self.auth = auth
    
    def initialize(self) -> bool:
        """구글 캘린더 클라이언트 초기화.

        인증은 **google_auth.GoogleAuth 가 전담**한다(§5.4). 캘린더와 할 일이 스코프를 합쳐
        한 번만 동의를 받고 같은 토큰(DPAPI 암호화)을 나눠 쓴다.

        ⚠ 여기서 **브라우저를 열지 않는다.** 예전 코드는 토큰이 없으면 부팅 중에 곧바로
        run_local_server 로 로그인 창을 띄웠다 — 상주 앱이 시작하자마자 브라우저를 여는 것은
        놀랍고, 그 사이 초기화가 멈춘다. 저장된 토큰이 있을 때만 붙고, 없으면 조용히
        False 를 돌려준다. 실제 로그인은 사용자가 화면에서 '연결' 을 눌렀을 때만 일어난다.
        """
        try:
            from googleapiclient.discovery import build

            creds = self._auth().credentials(interactive=False)
            if not creds:
                logger.info("Google 계정이 아직 연결되지 않았습니다 — 캘린더는 대기 상태입니다")
                return False

            self.service = build('calendar', 'v3', credentials=creds, cache_discovery=False)
            logger.info("구글 캘린더 API 클라이언트 초기화 완료")
            return True

        except ImportError as e:
            logger.error(f"구글 API 라이브러리가 설치되지 않았습니다: {e}")
            logger.error("pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client")
            return False
        except Exception as e:
            logger.error(f"구글 캘린더 클라이언트 초기화 실패: {e}")
            return False

    def _auth(self):
        """공용 인증 객체. app.py 가 만들어 넘겨 줬으면 그것을 쓰고, 아니면 직접 만든다
        (백엔드 단독 실행·테스트 대비)."""
        if self.auth is None:
            from .google_auth import GoogleAuth
            self.auth = GoogleAuth(str(self.credentials_file), str(self.token_file))
        return self.auth

    def get_events(self, time_min: Optional[datetime] = None, 
                   time_max: Optional[datetime] = None,
                   max_results: int = 100) -> List[Dict[str, Any]]:
        """
        캘린더 이벤트 조회
        
        Args:
            time_min: 조회 시작 시간 (None이면 현재 시간)
            time_max: 조회 종료 시간 (None이면 time_min + 30일)
            max_results: 최대 결과 수
        
        Returns:
            이벤트 리스트
        """
        if not self.service:
            logger.error("캘린더 서비스가 초기화되지 않았습니다.")
            return []
        
        try:
            # 기본값 설정
            if time_min is None:
                time_min = datetime.utcnow()
            if time_max is None:
                time_max = time_min + timedelta(days=30)
            
            # ISO 8601 형식으로 변환
            time_min_str = time_min.isoformat() + 'Z'
            time_max_str = time_max.isoformat() + 'Z'
            
            # 이벤트 조회
            events_result = self.service.events().list(
                calendarId='primary',
                timeMin=time_min_str,
                timeMax=time_max_str,
                maxResults=max_results,
                singleEvents=True,
                orderBy='startTime'
            ).execute()
            
            events = events_result.get('items', [])
            logger.info(f"캘린더 이벤트 {len(events)}개 조회 완료")
            self.last_error = None
            return events

        except Exception as e:
            logger.error(f"캘린더 이벤트 조회 실패: {e}")
            # get_all_events 와 같은 규칙 — 빈 목록만 돌려주면 위층은 '일정 없음'과 구분하지 못한다.
            try:
                from .tasks_client import explain_api_error
                self.last_error = explain_api_error(
                    e, api_label="Google Calendar API", scope_hint="calendar",
                    fallback="일정을 가져오지 못했습니다")
            except Exception:
                self.last_error = "일정을 가져오지 못했습니다"
            return []
    
    def get_all_events(self, max_results: int = 2500) -> List[Dict[str, Any]]:
        """
        모든 캘린더 이벤트 조회 (시간 제한 없음)
        
        Args:
            max_results: 최대 결과 수
        
        Returns:
            이벤트 리스트
        """
        if not self.service:
            logger.error("캘린더 서비스가 초기화되지 않았습니다.")
            return []
        
        try:
            # 조회 창을 정하고 **페이지를 끝까지** 받는다. 예전엔 timeMin 없이 한 페이지(최대 2500)만 받아서,
            # 몇 해 전부터 매일 반복하는 일정 하나만 있어도 과거 반복분이 첫 페이지를 채워 오늘·다가오는 일정이
            # 통째로 빠졌다 — 그런데 오류가 아니라 '일정 없음'으로 보였다(감사). 지난 60일 ~ 앞으로 1년.
            from datetime import timezone as _tz
            now = datetime.now(_tz.utc)
            time_min = (now - timedelta(days=CACHE_PAST_DAYS)).isoformat()
            time_max = (now + timedelta(days=CACHE_FUTURE_DAYS)).isoformat()
            events: List[Dict[str, Any]] = []
            page_token = None
            for _ in range(20):                        # 2500 × 20 — 그 이상은 화면·LLM 이 쓸 수 없다
                events_result = self.service.events().list(
                    calendarId='primary',
                    timeMin=time_min, timeMax=time_max,
                    maxResults=max_results,
                    singleEvents=True,
                    orderBy='startTime',
                    pageToken=page_token,
                ).execute()
                events.extend(events_result.get('items', []))
                page_token = events_result.get('nextPageToken')
                if not page_token:
                    break
            logger.info(f"캘린더 이벤트 {len(events)}개 조회 완료 (지난 60일 ~ 1년 뒤)")
            
            self.last_error = None
            return events

        except Exception as e:
            logger.error(f"캘린더 이벤트 조회 실패: {e}")
            # ⚠ 빈 리스트로 삼키면 위층은 '일정이 없다' 와 구분할 수 없다. 사유를 남긴다 —
            #   실제로 Calendar API 가 프로젝트에서 꺼져 있었는데(403 accessNotConfigured)
            #   화면도 LLM 도 "일정이 없습니다" 라고 답하고 있었다.
            try:
                from .tasks_client import explain_api_error
                self.last_error = explain_api_error(
                    e, api_label="Google Calendar API", scope_hint="calendar",
                    fallback="일정을 가져오지 못했습니다")
            except Exception:
                self.last_error = "일정을 가져오지 못했습니다"
            return []

    def format_event(self, event: Dict[str, Any]) -> str:
        """
        이벤트를 자연어 형태로 포맷팅
        
        Args:
            event: 구글 캘린더 이벤트 딕셔너리
        
        Returns:
            포맷팅된 이벤트 문자열
        """
        summary = event.get('summary', '제목 없음')
        start = event.get('start', {})
        end = event.get('end', {})
        location = event.get('location', '')
        description = event.get('description', '')
        
        # 시작 시간 파싱
        start_time_str = "시간 미정"
        if 'dateTime' in start:
            start_dt = datetime.fromisoformat(start['dateTime'].replace('Z', '+00:00'))
            start_time_str = start_dt.strftime('%Y년 %m월 %d일 %H:%M')
        elif 'date' in start:
            start_dt = datetime.fromisoformat(start['date'])
            start_time_str = start_dt.strftime('%Y년 %m월 %d일')
        
        # 종료 시간 파싱
        end_time_str = ""
        if 'dateTime' in end:
            end_dt = datetime.fromisoformat(end['dateTime'].replace('Z', '+00:00'))
            end_time_str = end_dt.strftime('%H:%M')
        elif 'date' in end:
            # 종일 일정의 end.date 는 **그날을 포함하지 않는다**(하루짜리 28일 → end 29일). 하루를 빼고,
            # 시작과 같은 날이면 적지 않는다 — 예전엔 하루짜리가 "28일 ~ 29일"로 LLM 에 갔다.
            end_dt = datetime.fromisoformat(end['date']) - timedelta(days=1)
            same_day = 'date' in start and end_dt.date() == datetime.fromisoformat(start['date']).date()
            end_time_str = "" if same_day else end_dt.strftime('%Y년 %m월 %d일')
        
        # 포맷팅
        result = f"- {summary}"
        if start_time_str != "시간 미정":
            result += f" ({start_time_str}"
            if end_time_str:
                result += f" ~ {end_time_str}"
            result += ")"
        if location:
            result += f" [장소: {location}]"
        if description:
            # 설명이 너무 길면 잘라내기
            desc_short = description[:100] + "..." if len(description) > 100 else description
            result += f" - {desc_short}"
        
        return result


