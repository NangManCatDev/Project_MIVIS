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


class GoogleCalendarClient:
    """구글 캘린더 API 클라이언트"""
    
    def __init__(self, credentials_file: str = "credentials.json", token_file: str = "token.json"):
        """
        Args:
            credentials_file: 구글 OAuth 인증 정보 파일 경로
            token_file: 저장된 토큰 파일 경로
        """
        self.credentials_file = Path(credentials_file)
        self.token_file = Path(token_file)
        self.service = None
        self._scopes = ['https://www.googleapis.com/auth/calendar.readonly']
    
    def initialize(self) -> bool:
        """구글 캘린더 클라이언트 초기화"""
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
            from googleapiclient.errors import HttpError
            
            creds = None
            
            # 저장된 토큰이 있는지 확인
            if self.token_file.exists():
                try:
                    creds = Credentials.from_authorized_user_file(str(self.token_file), self._scopes)
                except Exception as e:
                    logger.warning(f"저장된 토큰 로드 실패: {e}")
            
            # 토큰이 없거나 유효하지 않으면 새로 인증
            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    # 토큰 갱신 시도
                    try:
                        creds.refresh(Request())
                        logger.info("토큰 갱신 완료")
                    except Exception as e:
                        logger.warning(f"토큰 갱신 실패: {e}")
                        creds = None
                
                if not creds:
                    # 새로 인증
                    if not self.credentials_file.exists():
                        logger.error(f"인증 정보 파일을 찾을 수 없습니다: {self.credentials_file}")
                        logger.error("Google Cloud Console에서 OAuth 2.0 클라이언트 ID를 다운로드하여 credentials.json으로 저장하세요.")
                        return False
                    
                    flow = InstalledAppFlow.from_client_secrets_file(
                        str(self.credentials_file), self._scopes)
                    creds = flow.run_local_server(port=0)
                    logger.info("OAuth 인증 완료")
                
                # 토큰 저장
                with open(self.token_file, 'w') as token:
                    token.write(creds.to_json())
                logger.info(f"토큰 저장 완료: {self.token_file}")
            
            # 서비스 빌드
            self.service = build('calendar', 'v3', credentials=creds)
            logger.info("구글 캘린더 API 클라이언트 초기화 완료")
            return True
            
        except ImportError as e:
            logger.error(f"구글 API 라이브러리가 설치되지 않았습니다: {e}")
            logger.error("pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client")
            return False
        except Exception as e:
            logger.error(f"구글 캘린더 클라이언트 초기화 실패: {e}")
            return False
    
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
            
            return events
            
        except Exception as e:
            logger.error(f"캘린더 이벤트 조회 실패: {e}")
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
            # 이벤트 조회 (시간 제한 없음)
            events_result = self.service.events().list(
                calendarId='primary',
                maxResults=max_results,
                singleEvents=True,
                orderBy='startTime'
            ).execute()
            
            events = events_result.get('items', [])
            logger.info(f"캘린더 이벤트 {len(events)}개 조회 완료 (전체)")
            
            return events
            
        except Exception as e:
            logger.error(f"캘린더 이벤트 조회 실패: {e}")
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
            end_dt = datetime.fromisoformat(end['date'])
            end_time_str = end_dt.strftime('%Y년 %m월 %d일')
        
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


