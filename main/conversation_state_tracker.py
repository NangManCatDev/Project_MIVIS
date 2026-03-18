"""
대화 상태 추적기 모듈
SQLite 기반 대화 이벤트 및 상태 추적
"""
import logging
import sqlite3
from typing import Optional, Dict, Any, List
from datetime import datetime, timedelta
from pathlib import Path
import json

logger = logging.getLogger(__name__)


class ConversationStateTracker:
    """대화 상태 추적기 (SQLite 기반)"""
    
    def __init__(self, db_path: str = "jarvis_state.db"):
        """
        Args:
            db_path: SQLite 데이터베이스 파일 경로
        """
        self.db_path = Path(db_path)
        self.conn: Optional[sqlite3.Connection] = None
        self._initialize_database()
    
    def _initialize_database(self):
        """데이터베이스 초기화"""
        try:
            self.conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=10.0
            )
            self.conn.row_factory = sqlite3.Row
            
            # 테이블 생성
            cursor = self.conn.cursor()
            
            # 대화 이벤트 테이블
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS conversation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    content TEXT,
                    timestamp DATETIME NOT NULL,
                    metadata TEXT
                )
            """)
            
            # 세션 상태 테이블
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS session_state (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at DATETIME NOT NULL
                )
            """)
            
            # 인덱스 생성 (성능 향상)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_events_timestamp 
                ON conversation_events(timestamp)
            """)
            
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_events_type 
                ON conversation_events(event_type)
            """)
            
            self.conn.commit()
            logger.info(f"대화 상태 추적기 초기화 완료: {self.db_path}")
        except Exception as e:
            logger.error(f"데이터베이스 초기화 실패: {e}")
            raise
    
    def track_user_message(self, message: str, timestamp: Optional[datetime] = None):
        """사용자 메시지 추적"""
        if timestamp is None:
            timestamp = datetime.now()
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO conversation_events (event_type, content, timestamp, metadata)
                VALUES (?, ?, ?, ?)
            """, (
                "user_message",
                message,
                timestamp.isoformat(),
                json.dumps({"length": len(message)}, ensure_ascii=False)
            ))
            self.conn.commit()
            logger.debug(f"사용자 메시지 추적: {message[:50]}...")
        except Exception as e:
            logger.error(f"사용자 메시지 추적 실패: {e}")
    
    def track_ai_message(self, message: str, timestamp: Optional[datetime] = None):
        """AI 메시지 추적"""
        if timestamp is None:
            timestamp = datetime.now()
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO conversation_events (event_type, content, timestamp, metadata)
                VALUES (?, ?, ?, ?)
            """, (
                "ai_message",
                message,
                timestamp.isoformat(),
                json.dumps({"length": len(message)}, ensure_ascii=False)
            ))
            self.conn.commit()
            logger.debug(f"AI 메시지 추적: {message[:50]}...")
        except Exception as e:
            logger.error(f"AI 메시지 추적 실패: {e}")
    
    def track_user_activity(self, activity_type: str, metadata: Optional[Dict[str, Any]] = None):
        """사용자 활동 추적 (GUI 상호작용, 음성 인식 활성화 등)"""
        timestamp = datetime.now()
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO conversation_events (event_type, content, timestamp, metadata)
                VALUES (?, ?, ?, ?)
            """, (
                "user_activity",
                activity_type,
                timestamp.isoformat(),
                json.dumps(metadata or {}, ensure_ascii=False)
            ))
            self.conn.commit()
            logger.debug(f"사용자 활동 추적: {activity_type}")
        except Exception as e:
            logger.error(f"사용자 활동 추적 실패: {e}")
    
    def get_recent_activity(self, minutes: int = 10) -> List[Dict[str, Any]]:
        """최근 활동 정보 조회"""
        try:
            cutoff_time = datetime.now() - timedelta(minutes=minutes)
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT event_type, content, timestamp, metadata
                FROM conversation_events
                WHERE timestamp >= ?
                ORDER BY timestamp DESC
            """, (cutoff_time.isoformat(),))
            
            results = []
            for row in cursor.fetchall():
                results.append({
                    "event_type": row["event_type"],
                    "content": row["content"],
                    "timestamp": datetime.fromisoformat(row["timestamp"]),
                    "metadata": json.loads(row["metadata"] or "{}")
                })
            return results
        except Exception as e:
            logger.error(f"최근 활동 조회 실패: {e}")
            return []
    
    def get_conversation_turn_count(self, minutes: int = 10) -> int:
        """최근 대화 턴 수 조회"""
        try:
            cutoff_time = datetime.now() - timedelta(minutes=minutes)
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT COUNT(*) as count
                FROM conversation_events
                WHERE timestamp >= ?
                AND event_type IN ('user_message', 'ai_message')
            """, (cutoff_time.isoformat(),))
            
            row = cursor.fetchone()
            return row["count"] if row else 0
        except Exception as e:
            logger.error(f"대화 턴 수 조회 실패: {e}")
            return 0
    
    def get_last_user_utterance_time(self) -> Optional[datetime]:
        """마지막 사용자 발화 시간"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT timestamp
                FROM conversation_events
                WHERE event_type = 'user_message'
                ORDER BY timestamp DESC
                LIMIT 1
            """)
            
            row = cursor.fetchone()
            if row:
                return datetime.fromisoformat(row["timestamp"])
            return None
        except Exception as e:
            logger.error(f"마지막 사용자 발화 시간 조회 실패: {e}")
            return None
    
    def get_last_ai_utterance_time(self) -> Optional[datetime]:
        """마지막 AI 발화 시간"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT timestamp
                FROM conversation_events
                WHERE event_type = 'ai_message'
                ORDER BY timestamp DESC
                LIMIT 1
            """)
            
            row = cursor.fetchone()
            if row:
                return datetime.fromisoformat(row["timestamp"])
            return None
        except Exception as e:
            logger.error(f"마지막 AI 발화 시간 조회 실패: {e}")
            return None
    
    def is_user_active(self, inactive_threshold_minutes: int = 30) -> bool:
        """
        사용자 활성 상태 판단
        
        Args:
            inactive_threshold_minutes: 비활성으로 간주할 시간 (분)
        
        Returns:
            True if 사용자가 활성 상태
        """
        try:
            cutoff_time = datetime.now() - timedelta(minutes=inactive_threshold_minutes)
            cursor = self.conn.cursor()
            
            # 최근 사용자 활동 확인
            cursor.execute("""
                SELECT COUNT(*) as count
                FROM conversation_events
                WHERE timestamp >= ?
                AND event_type IN ('user_message', 'user_activity')
            """, (cutoff_time.isoformat(),))
            
            row = cursor.fetchone()
            count = row["count"] if row else 0
            
            # 최근 활동이 있으면 활성
            return count > 0
        except Exception as e:
            logger.error(f"사용자 활성 상태 판단 실패: {e}")
            # 오류 시 안전하게 비활성으로 간주
            return False
    
    def get_session_start_time(self) -> Optional[datetime]:
        """세션 시작 시간 조회"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT value, updated_at
                FROM session_state
                WHERE key = 'session_start_time'
            """)
            
            row = cursor.fetchone()
            if row:
                return datetime.fromisoformat(row["updated_at"])
            return None
        except Exception as e:
            logger.error(f"세션 시작 시간 조회 실패: {e}")
            return None
    
    def set_session_start_time(self, timestamp: Optional[datetime] = None):
        """세션 시작 시간 설정"""
        if timestamp is None:
            timestamp = datetime.now()
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO session_state (key, value, updated_at)
                VALUES (?, ?, ?)
            """, (
                "session_start_time",
                timestamp.isoformat(),
                timestamp.isoformat()
            ))
            self.conn.commit()
        except Exception as e:
            logger.error(f"세션 시작 시간 설정 실패: {e}")
    
    def close(self):
        """데이터베이스 연결 종료"""
        if self.conn:
            self.conn.close()
            self.conn = None
            logger.info("대화 상태 추적기 연결 종료")


