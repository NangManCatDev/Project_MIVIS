"""
사용자 모드 관리 모듈
quiet / normal / proactive 모드 관리
"""
import logging
import sqlite3
from enum import Enum
from typing import Optional
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


class UserMode(Enum):
    """사용자 모드"""
    QUIET = "quiet"  # 이벤트(긴급)만 허용
    NORMAL = "normal"  # 이벤트 + 조건부 후속 질문
    PROACTIVE = "proactive"  # 제안 빈도 상향


class UserModeManager:
    """사용자 모드 관리자"""
    
    def __init__(self, db_path: str = "jarvis_state.db"):
        """
        Args:
            db_path: SQLite 데이터베이스 파일 경로 (ConversationStateTracker와 동일)
        """
        self.db_path = Path(db_path)
        self.conn: Optional[sqlite3.Connection] = None
        self._session_override: Optional[UserMode] = None
        self._initialize_database()
    
    def _initialize_database(self):
        """데이터베이스 초기화 (session_state 테이블 사용)"""
        try:
            self.conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=10.0
            )
            self.conn.row_factory = sqlite3.Row
            
            # session_state 테이블이 없으면 생성 (ConversationStateTracker가 생성하지만 안전장치)
            cursor = self.conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS session_state (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at DATETIME NOT NULL
                )
            """)
            self.conn.commit()
            
            # 기본 모드가 없으면 normal로 설정
            if not self._has_mode_in_db():
                self._save_mode_to_db(UserMode.NORMAL)
            
            logger.info("사용자 모드 관리자 초기화 완료")
        except Exception as e:
            logger.error(f"사용자 모드 관리자 초기화 실패: {e}")
            raise
    
    def _has_mode_in_db(self) -> bool:
        """데이터베이스에 모드가 저장되어 있는지 확인"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT COUNT(*) as count
                FROM session_state
                WHERE key = 'user_mode'
            """)
            row = cursor.fetchone()
            return row["count"] > 0 if row else False
        except Exception as e:
            logger.error(f"모드 존재 확인 실패: {e}")
            return False
    
    def _save_mode_to_db(self, mode: UserMode):
        """모드를 데이터베이스에 저장"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO session_state (key, value, updated_at)
                VALUES (?, ?, ?)
            """, (
                "user_mode",
                mode.value,
                datetime.now().isoformat()
            ))
            self.conn.commit()
            logger.info(f"사용자 모드 저장: {mode.value}")
        except Exception as e:
            logger.error(f"모드 저장 실패: {e}")
    
    def _load_mode_from_db(self) -> UserMode:
        """데이터베이스에서 모드 로드"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT value
                FROM session_state
                WHERE key = 'user_mode'
            """)
            row = cursor.fetchone()
            if row:
                mode_str = row["value"]
                return UserMode(mode_str)
            return UserMode.NORMAL  # 기본값
        except Exception as e:
            logger.error(f"모드 로드 실패: {e}")
            return UserMode.NORMAL  # 기본값
    
    def get_current_mode(self) -> UserMode:
        """현재 모드 조회"""
        # 세션 override가 있으면 우선
        if self._session_override is not None:
            return self._session_override
        
        # 데이터베이스에서 로드
        return self._load_mode_from_db()
    
    def set_mode(self, mode: UserMode, session_override: bool = False):
        """
        모드 설정
        
        Args:
            mode: 설정할 모드
            session_override: True면 세션 override만 설정 (DB 저장 안 함)
        """
        if session_override:
            self._session_override = mode
            logger.info(f"사용자 모드 세션 override: {mode.value}")
        else:
            self._session_override = None
            self._save_mode_to_db(mode)
            logger.info(f"사용자 모드 설정: {mode.value}")
    
    def should_allow_utterance(self, request_priority: str, trigger_type: str) -> bool:
        """
        모드 기반 발화 허용 판단
        
        Args:
            request_priority: 요청 우선순위 (low / normal / high)
            trigger_type: 트리거 타입 (event / followup / system)
        
        Returns:
            True if 발화 허용
        """
        mode = self.get_current_mode()
        
        if mode == UserMode.QUIET:
            # quiet 모드: priority=high 이벤트만 허용
            return request_priority == "high" and trigger_type == "event"
        
        elif mode == UserMode.NORMAL:
            # normal 모드: 이벤트 + 조건부 후속 질문 (종결형 아님은 FollowupAnalyzer에서 판단)
            return trigger_type in ("event", "followup", "system")
        
        elif mode == UserMode.PROACTIVE:
            # proactive 모드: 모든 발화 허용 (침묵 조건만 적용)
            return True
        
        return False
    
    def close(self):
        """데이터베이스 연결 종료"""
        if self.conn:
            self.conn.close()
            self.conn = None


