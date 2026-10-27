"""
대화 상태 추적기 모듈
SQLite 기반 대화 이벤트 및 상태 추적
"""
import logging
import sqlite3
import uuid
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
        # ORC-903: 'intention:<cid>' 키의 유일한 writer 는 IntentionStore 다.
        # 붙어 있으면 그쪽으로 위임하고, 없으면(초기화 실패·단독 테스트) 예전처럼
        # 여기서 직접 쓴다 — 저장소가 없다고 BDI 가 통째로 멈추면 안 된다.
        self._intention_store = None
        # 기억을 남의 세션에서 빌려 오는 대화(전화 등). cid → 본체 cid.
        # 이력은 자기 cid 로 쌓고 belief/desire/intention 만 본체를 본다(alias_memory 참조).
        # 프로세스 수명 동안만 유지 — 통화 대화는 앱을 다시 켜면 그냥 지난 대화가 된다.
        self._memory_alias: Dict[str, str] = {}
        self._initialize_database()

    def attach_intention_store(self, store) -> None:
        """IntentionStore 를 연결한다. 이 시점부터 intention KV 쓰기·삭제가 그쪽으로 간다."""
        self._intention_store = store
    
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

            # 대화 이벤트 테이블 (멀티세션: conversation_id 로 세션 구분)
            # user_message/ai_message 는 cid 를 가지며, 사용자 존재 핑(user_activity)은
            # 사람 단위 글로벌 신호라 cid=NULL 로 둔다(is_user_active 가 전체 스캔).
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS conversation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT,
                    event_type TEXT NOT NULL,
                    content TEXT,
                    timestamp DATETIME NOT NULL,
                    metadata TEXT
                )
            """)

            # 대화(세션) 목록 테이블 — 탭/보관소의 단위
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id          TEXT PRIMARY KEY,
                    title       TEXT,
                    created_at  DATETIME NOT NULL,
                    updated_at  DATETIME NOT NULL,
                    archived    INTEGER NOT NULL DEFAULT 0
                )
            """)

            # 세션 상태 테이블 (belief 는 'beliefs:<cid>' 네임스페이스 키로 세션별 저장.
            # user_mode 키는 글로벌 — user_mode.py 가 같은 테이블을 공유하므로 PK 형태는 유지.)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS session_state (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at DATETIME NOT NULL
                )
            """)

            # 기존 DB 마이그레이션: conversation_events 에 conversation_id 컬럼이 없으면 추가.
            # (CREATE TABLE IF NOT EXISTS 는 기존 테이블 스키마를 바꾸지 않으므로 ALTER 필요.)
            cursor.execute("PRAGMA table_info(conversation_events)")
            cols = {row[1] for row in cursor.fetchall()}
            if "conversation_id" not in cols:
                cursor.execute("ALTER TABLE conversation_events ADD COLUMN conversation_id TEXT")
                logger.info("conversation_events 에 conversation_id 컬럼 추가(마이그레이션)")

            # 인덱스 — 세션 스코프 조회용 복합 + 글로벌 스캔(is_user_active)용 단일 유지
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_events_conv_ts
                ON conversation_events(conversation_id, timestamp)
            """)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_events_conv_type
                ON conversation_events(conversation_id, event_type)
            """)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_events_timestamp
                ON conversation_events(timestamp)
            """)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_conv_updated
                ON conversations(archived, updated_at)
            """)

            # 경로 지도 좌표. 메시지 본문의 [[ROUTE:<id>]] 가 이 표를 가리킨다.
            #
            # 왜 DB 인가: 좌표는 원래 TransportService 의 메모리 고리(최근 20건)에만 있어서
            # 앱을 껐다 켜면 사라졌다 — 대화는 복원되는데 지도만 빈칸이 됐다. 본문에 좌표를
            # 넣을 수는 없다(경로 하나가 900쌍). 그래서 본문에는 짧은 id 만 남기고 실물은
            # 여기 둔다. conversation_id 를 함께 저장해 대화 초기화 때 같이 지운다.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS route_geometries (
                    route_id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    geometry TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                )
            """)
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_route_conv
                ON route_geometries(conversation_id, timestamp)
            """)

            self.conn.commit()
            logger.info(f"대화 상태 추적기 초기화 완료: {self.db_path}")
        except Exception as e:
            logger.error(f"데이터베이스 초기화 실패: {e}")
            raise
    
    # ─── 경로 지도 좌표 ─────────────────────────────────────────────────────
    def save_route_geometry(self, route_id: str, conversation_id: Optional[str],
                            geometry: Dict[str, Any]) -> bool:
        """경로 좌표를 영속 저장. 같은 id 면 덮어쓴다."""
        if not route_id or not geometry:
            return False
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO route_geometries
                    (route_id, conversation_id, geometry, timestamp)
                VALUES (?, ?, ?, ?)
            """, (route_id, conversation_id,
                  json.dumps(geometry, ensure_ascii=False),
                  datetime.now().isoformat()))
            self.conn.commit()
            return True
        except Exception as e:
            logger.error(f"경로 좌표 저장 실패[{route_id}]: {e}")
            return False

    def get_route_geometry(self, route_id: str) -> Optional[Dict[str, Any]]:
        """저장된 경로 좌표. 없으면 None."""
        if not route_id:
            return None
        try:
            cursor = self.conn.cursor()
            cursor.execute(
                "SELECT geometry FROM route_geometries WHERE route_id = ?", (route_id,))
            row = cursor.fetchone()
            return json.loads(row[0]) if row else None
        except Exception as e:
            logger.error(f"경로 좌표 조회 실패[{route_id}]: {e}")
            return None

    def clear_route_geometries(self, conversation_id: str) -> int:
        """대화 초기화 시 그 대화의 경로 좌표도 함께 지운다(고아 데이터 방지)."""
        try:
            cursor = self.conn.cursor()
            cursor.execute(
                "DELETE FROM route_geometries WHERE conversation_id = ?", (conversation_id,))
            self.conn.commit()
            return cursor.rowcount
        except Exception as e:
            logger.error(f"경로 좌표 삭제 실패[{conversation_id}]: {e}")
            return 0

    def track_user_message(self, conversation_id: str, message: str,
                            timestamp: Optional[datetime] = None):
        """사용자 메시지 추적(세션별)"""
        if timestamp is None:
            timestamp = datetime.now()
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO conversation_events (conversation_id, event_type, content, timestamp, metadata)
                VALUES (?, ?, ?, ?, ?)
            """, (
                conversation_id,
                "user_message",
                message,
                timestamp.isoformat(),
                json.dumps({"length": len(message)}, ensure_ascii=False)
            ))
            self.conn.commit()
            self.touch_conversation(conversation_id)
            logger.debug(f"사용자 메시지 추적[{conversation_id}]: {message[:50]}...")
        except Exception as e:
            logger.error(f"사용자 메시지 추적 실패: {e}")

    def track_ai_message(self, conversation_id: str, message: str,
                         timestamp: Optional[datetime] = None,
                         metadata: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """AI 메시지 추적(세션별). 방금 넣은 행 id 를 돌려준다(실패하면 None).

        metadata: **선택**. 이 메서드는 원래 metadata 를 자기가 만들어 넣었고(length),
            호출자가 끼워 넣을 자리가 없었다. 지금은 호출자가 주면 그 위에 얹는다 —
            기존 호출자(2인자)는 그대로 두고, 아는 것이 더 있는 호출자만 실으면 된다.
            ⚠ length 는 항상 여기서 계산한다. 호출자가 length 를 덮어쓰면 저장본 길이와
              메타가 어긋나므로 그럴 값은 주지 마라.

        행 id 를 돌려주는 이유: 발화된 일본어 원문(F-7 'TTS 원문')처럼 **이 행을 넣은
        뒤에야 알게 되는 값**이 있다. 그때 attach_event_metadata(id, ...) 로 그 행을
        정확히 집어 붙인다 — '이 대화의 마지막 ai_message' 로 찾으면 그 사이에 다음
        턴이 끼어들었을 때 엉뚱한 답변에 붙는다.
        """
        if timestamp is None:
            timestamp = datetime.now()
        try:
            meta: Dict[str, Any] = dict(metadata or {})
            meta["length"] = len(message)
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO conversation_events (conversation_id, event_type, content, timestamp, metadata)
                VALUES (?, ?, ?, ?, ?)
            """, (
                conversation_id,
                "ai_message",
                message,
                timestamp.isoformat(),
                json.dumps(meta, ensure_ascii=False)
            ))
            self.conn.commit()
            row_id = cursor.lastrowid
            self.touch_conversation(conversation_id)
            logger.debug(f"AI 메시지 추적[{conversation_id}]: {message[:50]}...")
            return int(row_id) if row_id else None
        except Exception as e:
            logger.error(f"AI 메시지 추적 실패: {e}")
            return None

    def attach_event_metadata(self, event_id: int, extra: Dict[str, Any]) -> bool:
        """이미 넣은 이벤트 행의 metadata 에 값을 **얹는다**(덮어쓰지 않고 병합).

        나중에야 알게 되는 값을 위한 문이다. 대표적인 것이 통화의 '발화된 일본어 원문' —
        답변 행은 한국어가 끝나는 순간 저장되는데, 실제로 발화되는 일본어는 그 뒤에
        음성 에이전트가 LLM 을 한 번 더 돌려야 나온다.

        ⚠ 병합이지 치환이 아니다. 통째로 쓰면 length 같은 원래 값이 사라지고, 그러면
          이 표를 읽는 다른 곳이 조용히 KeyError 대신 '없음'을 보게 된다.
        """
        if not event_id or not extra:
            return False
        try:
            cursor = self.conn.cursor()
            cursor.execute(
                "SELECT metadata FROM conversation_events WHERE id = ?", (int(event_id),))
            row = cursor.fetchone()
            if row is None:
                logger.debug("metadata 를 붙일 이벤트가 없다(id=%s)", event_id)
                return False
            try:
                meta = json.loads(row["metadata"] or "{}") or {}
            except Exception:
                meta = {}                      # 깨진 메타는 버린다 — 새 값이 더 정확하다
            meta.update(extra)
            cursor.execute("UPDATE conversation_events SET metadata = ? WHERE id = ?",
                           (json.dumps(meta, ensure_ascii=False), int(event_id)))
            self.conn.commit()
            return True
        except Exception as e:
            logger.error(f"이벤트 metadata 갱신 실패(id={event_id}): {e}")
            return False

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
    
    def get_recent_activity(self, conversation_id: Optional[str] = None,
                            minutes: int = 10) -> List[Dict[str, Any]]:
        """최근 활동 조회. conversation_id 지정 시 그 세션만, None 이면 전체(글로벌 리듬용)."""
        try:
            cutoff_time = datetime.now() - timedelta(minutes=minutes)
            cursor = self.conn.cursor()
            if conversation_id is None:
                cursor.execute("""
                    SELECT event_type, content, timestamp, metadata
                    FROM conversation_events
                    WHERE timestamp >= ?
                    ORDER BY timestamp DESC
                """, (cutoff_time.isoformat(),))
            else:
                cursor.execute("""
                    SELECT event_type, content, timestamp, metadata
                    FROM conversation_events
                    WHERE conversation_id = ? AND timestamp >= ?
                    ORDER BY timestamp DESC
                """, (conversation_id, cutoff_time.isoformat(),))
            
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
    
    def get_recent_messages(self, conversation_id: str, limit: int = 30) -> List[Dict[str, Any]]:
        """복원용: 해당 세션의 user/ai 메시지를 시간순(오래된→최신)으로 최대 limit개 조회.
        반환 항목: {"role": "user"/"assistant", "content": str, "timestamp": ISO str}."""
        try:
            cursor = self.conn.cursor()
            # 최신 limit개를 id DESC 로 뽑은 뒤 뒤집어 오래된→최신으로(=대화 순서).
            cursor.execute("""
                SELECT event_type, content, timestamp
                FROM conversation_events
                WHERE conversation_id = ? AND event_type IN ('user_message', 'ai_message')
                ORDER BY id DESC
                LIMIT ?
            """, (conversation_id, limit,))
            rows = cursor.fetchall()
            out = []
            for row in reversed(rows):
                out.append({
                    "role": "user" if row["event_type"] == "user_message" else "assistant",
                    "content": row["content"] or "",
                    "timestamp": row["timestamp"],
                })
            return out
        except Exception as e:
            logger.error(f"최근 메시지 조회 실패: {e}")
            return []

    def clear_conversation_events(self, conversation_id: str):
        """해당 세션의 대화 이벤트만 삭제. belief/세션상태는 건드리지 않음."""
        try:
            self.conn.execute(
                "DELETE FROM conversation_events WHERE conversation_id = ?",
                (conversation_id,))
            self.conn.commit()
        except Exception as e:
            logger.error(f"대화 이벤트 삭제 실패: {e}")

    def clear_beliefs(self, conversation_id: str):
        """해당 세션의 BDI 상태(belief/desire/intention) 삭제. 대화 초기화 시 함께 비운다.

        intention 쪽은 Store 에 위임한다(ORC-903) — 표와 KV 가 함께 비워져야
        지웠는데 다음 턴에 미러가 되살아나는 일이 없다.
        """
        try:
            if self._intention_store is not None:
                self._intention_store.delete_conversation(conversation_id)
                keys = [f"beliefs:{conversation_id}", f"desires:{conversation_id}"]
            else:
                keys = [f"beliefs:{conversation_id}", f"desires:{conversation_id}",
                        f"intention:{conversation_id}"]
            self.conn.execute(
                "DELETE FROM session_state WHERE key IN (%s)" % ",".join("?" * len(keys)),
                keys)
            self.conn.commit()
        except Exception as e:
            logger.error(f"belief 삭제 실패: {e}")

    def get_conversation_turn_count(self, conversation_id: Optional[str] = None,
                                    minutes: int = 10) -> int:
        """최근 대화 턴 수. conversation_id 지정 시 그 세션만, None 이면 전체."""
        try:
            cutoff_time = datetime.now() - timedelta(minutes=minutes)
            cursor = self.conn.cursor()
            if conversation_id is None:
                cursor.execute("""
                    SELECT COUNT(*) as count FROM conversation_events
                    WHERE timestamp >= ? AND event_type IN ('user_message', 'ai_message')
                """, (cutoff_time.isoformat(),))
            else:
                cursor.execute("""
                    SELECT COUNT(*) as count FROM conversation_events
                    WHERE conversation_id = ? AND timestamp >= ?
                    AND event_type IN ('user_message', 'ai_message')
                """, (conversation_id, cutoff_time.isoformat(),))
            
            row = cursor.fetchone()
            return row["count"] if row else 0
        except Exception as e:
            logger.error(f"대화 턴 수 조회 실패: {e}")
            return 0
    
    def get_last_user_utterance_time(self, conversation_id: Optional[str] = None) -> Optional[datetime]:
        """마지막 사용자 발화 시간. cid 지정 시 그 세션, None 이면 전체(글로벌 리듬용)."""
        try:
            cursor = self.conn.cursor()
            if conversation_id is None:
                cursor.execute("""
                    SELECT timestamp FROM conversation_events
                    WHERE event_type = 'user_message' ORDER BY timestamp DESC LIMIT 1
                """)
            else:
                cursor.execute("""
                    SELECT timestamp FROM conversation_events
                    WHERE conversation_id = ? AND event_type = 'user_message'
                    ORDER BY timestamp DESC LIMIT 1
                """, (conversation_id,))
            
            row = cursor.fetchone()
            if row:
                return datetime.fromisoformat(row["timestamp"])
            return None
        except Exception as e:
            logger.error(f"마지막 사용자 발화 시간 조회 실패: {e}")
            return None
    
    def get_last_ai_utterance_time(self, conversation_id: Optional[str] = None) -> Optional[datetime]:
        """마지막 AI 발화 시간. cid 지정 시 그 세션, None 이면 전체."""
        try:
            cursor = self.conn.cursor()
            if conversation_id is None:
                cursor.execute("""
                    SELECT timestamp FROM conversation_events
                    WHERE event_type = 'ai_message' ORDER BY timestamp DESC LIMIT 1
                """)
            else:
                cursor.execute("""
                    SELECT timestamp FROM conversation_events
                    WHERE conversation_id = ? AND event_type = 'ai_message'
                    ORDER BY timestamp DESC LIMIT 1
                """, (conversation_id,))
            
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
    
    def get_session_start_time(self, conversation_id: Optional[str] = None) -> Optional[datetime]:
        """세션 시작 시간. cid 지정 시 그 세션('session_start_time:<cid>'),
        None 이면 가장 최근 세션 시작 시각(글로벌 인사 1회 판정용)."""
        try:
            cursor = self.conn.cursor()
            if conversation_id is None:
                cursor.execute("""
                    SELECT updated_at FROM session_state
                    WHERE key LIKE 'session_start_time:%'
                    ORDER BY updated_at DESC LIMIT 1
                """)
            else:
                cursor.execute(
                    "SELECT value, updated_at FROM session_state WHERE key = ?",
                    (f"session_start_time:{conversation_id}",))
            row = cursor.fetchone()
            if row:
                return datetime.fromisoformat(row["updated_at"])
            return None
        except Exception as e:
            logger.error(f"세션 시작 시간 조회 실패: {e}")
            return None

    def set_session_start_time(self, conversation_id: str,
                               timestamp: Optional[datetime] = None):
        """해당 세션의 시작 시간 설정"""
        if timestamp is None:
            timestamp = datetime.now()
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO session_state (key, value, updated_at)
                VALUES (?, ?, ?)
            """, (
                f"session_start_time:{conversation_id}",
                timestamp.isoformat(),
                timestamp.isoformat()
            ))
            self.conn.commit()
        except Exception as e:
            logger.error(f"세션 시작 시간 설정 실패: {e}")

    # ─── 기억을 공유하는 세션 (전화 등) ───────────────────────────────────────
    # 통화는 대화 **이력**은 따로 가져야 하고(맥락 오염 방지) **기억**은 같이 써야 한다
    # — 폰으로 건 MIVIS 가 나를 모르면 비서가 아니라 낯선 사람이다.
    #
    # 그래서 갈라지는 지점을 여기 한 곳으로 모은다: conversation_events(이력)는 진짜 cid 로
    # 남고, belief/desire/intention 키만 별칭을 통해 본체 세션을 가리킨다. 이걸 app 쪽
    # 호출부 15곳에 흩뿌리면 한 곳만 빠뜨려도 기억이 조용히 갈라진다.
    def alias_memory(self, conversation_id: str, base_conversation_id: str):
        """conversation_id 의 belief/desire/intention 을 base 세션 것으로 잇는다."""
        if conversation_id and base_conversation_id and conversation_id != base_conversation_id:
            self._memory_alias[conversation_id] = base_conversation_id

    def unalias_memory(self, conversation_id: str):
        self._memory_alias.pop(conversation_id, None)

    def _mem_cid(self, conversation_id: str) -> str:
        """belief/desire/intention 키에 쓸 세션 id — 별칭이 있으면 본체를 돌려준다."""
        return self._memory_alias.get(conversation_id, conversation_id)

    # ─── Belief 영속 (BDI Belief 층, 세션별) ──────────────────────────────────
    # 'beliefs:<cid>' 네임스페이스 키로 세션별 저장 → A 세션 belief 가 B 로 새지 않음(격리).
    # 매 턴 system_suffix 로 다음 턴 프롬프트에 되먹임(app._format_belief_block).
    def get_beliefs(self, conversation_id: str) -> Dict[str, Any]:
        """해당 세션의 belief 딕셔너리 반환. 없으면 {}. 형식: {"facts":[...], "updated_at":..., "turn":N}"""
        try:
            cursor = self.conn.cursor()
            cursor.execute("SELECT value FROM session_state WHERE key = ?",
                           (f"beliefs:{self._mem_cid(conversation_id)}",))
            row = cursor.fetchone()
            if row and row["value"]:
                return json.loads(row["value"]) or {}
            return {}
        except Exception as e:
            logger.error(f"belief 조회 실패: {e}")
            return {}

    def set_beliefs(self, conversation_id: str, beliefs: Dict[str, Any]):
        """해당 세션의 belief 를 JSON 으로 저장(INSERT OR REPLACE)."""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO session_state (key, value, updated_at)
                VALUES (?, ?, ?)
            """, (
                f"beliefs:{self._mem_cid(conversation_id)}",
                json.dumps(beliefs, ensure_ascii=False),
                datetime.now().isoformat(),
            ))
            self.conn.commit()
        except Exception as e:
            logger.error(f"belief 저장 실패: {e}")

    # ── Desire/Intention (BDI) — belief 와 동일하게 세션별 격리 키로 저장 ──────────
    # 'desires:<cid>'  형식: {"items":[{"text":...}], "updated_at":..., "turn":N}
    # 'intention:<cid>' 형식: {"action":..., "reason":..., "proactive":bool, "updated_at":..., "turn":N}
    def _get_json_state(self, key: str) -> Dict[str, Any]:
        try:
            cursor = self.conn.cursor()
            cursor.execute("SELECT value FROM session_state WHERE key = ?", (key,))
            row = cursor.fetchone()
            if row and row["value"]:
                return json.loads(row["value"]) or {}
            return {}
        except Exception as e:
            logger.error(f"상태 조회 실패({key}): {e}")
            return {}

    def _set_json_state(self, key: str, value: Dict[str, Any]):
        try:
            cursor = self.conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO session_state (key, value, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), datetime.now().isoformat()))
            self.conn.commit()
        except Exception as e:
            logger.error(f"상태 저장 실패({key}): {e}")

    # MAIN CHAT(pane-shell)이 가리키는 대화. 기동 때 '가장 최근에 갱신된 대화'로 고르면, 탭에서 쓰거나 보관소에서
    # 다시 연(updated_at 이 오른) 대화가 다음 실행 때 메인 자리를 차지하고 원래 메인은 화면에서 사라졌다(감사).
    def get_main_conversation(self) -> Optional[str]:
        return (self._get_json_state("main_conversation") or {}).get("cid") or None

    def set_main_conversation(self, conversation_id: str):
        self._set_json_state("main_conversation", {"cid": conversation_id})

    def get_desires(self, conversation_id: str) -> Dict[str, Any]:
        """해당 세션의 Desire(사용자가 이루려는 것) 반환. 없으면 {}."""
        return self._get_json_state(f"desires:{self._mem_cid(conversation_id)}")

    def set_desires(self, conversation_id: str, desires: Dict[str, Any]):
        self._set_json_state(f"desires:{self._mem_cid(conversation_id)}", desires)

    def get_intention(self, conversation_id: str) -> Dict[str, Any]:
        """해당 세션의 Intention(AI 가 다음에 할 행동) 반환. 없으면 {}."""
        return self._get_json_state(f"intention:{self._mem_cid(conversation_id)}")

    def set_intention(self, conversation_id: str, intention: Dict[str, Any]):
        """ORC-903 — Store 가 붙어 있으면 그쪽 연결·트랜잭션으로 쓴다.

        두 연결이 같은 키를 쓰면 본 테이블 INSERT 는 store 에서 성공하고 미러는 여기서
        실패하는 일이 생긴다. 그러면 신 UI 와 구 UI 가 다른 말을 한다(ORC-902 플래핑).
        """
        if self._intention_store is not None:
            self._intention_store.mirror_write(self._mem_cid(conversation_id), intention)
            return
        self._set_json_state(f"intention:{self._mem_cid(conversation_id)}", intention)

    def summarize_conversation(self, conversation_id: str,
                               max_facts: int = 3, preview_len: int = 60) -> Dict[str, Any]:
        """보관소 미리보기용 DB-즉시 요약(LLM 없음). 반환:
        {turn_count, preview(첫 사용자 메시지 일부), belief_facts(상위 N개), belief_count}."""
        out = {"turn_count": 0, "preview": "", "belief_facts": [], "belief_count": 0}
        try:
            cursor = self.conn.cursor()
            # 사용자 메시지 수 = 대략의 '턴 수'(질문 횟수).
            cursor.execute("""
                SELECT COUNT(*) AS n FROM conversation_events
                WHERE conversation_id = ? AND event_type = 'user_message'
            """, (conversation_id,))
            r = cursor.fetchone()
            out["turn_count"] = int(r["n"]) if r and r["n"] is not None else 0

            # 첫 사용자 메시지(주제 단서) — 가장 오래된 것 1개.
            cursor.execute("""
                SELECT content FROM conversation_events
                WHERE conversation_id = ? AND event_type = 'user_message'
                ORDER BY id ASC LIMIT 1
            """, (conversation_id,))
            r = cursor.fetchone()
            if r and r["content"]:
                txt = " ".join(str(r["content"]).split())   # 개행/공백 정리
                out["preview"] = txt[:preview_len] + ("…" if len(txt) > preview_len else "")
        except Exception as e:
            logger.error(f"대화 요약(이벤트) 실패: {e}")

        # belief 사실 상위 N개 + 총 개수.
        try:
            beliefs = self.get_beliefs(conversation_id) or {}
            facts = beliefs.get("facts") or []
            if isinstance(facts, list):
                out["belief_count"] = len(facts)
                # 마이그레이션 뒤 사실은 dict({text, category, source}) 다 — str() 하면 미리보기·검색에 원문이 그대로 나왔다.
                out["belief_facts"] = [str(f.get("text") or "") if isinstance(f, dict) else str(f)
                                       for f in facts[:max_facts]]
        except Exception as e:
            logger.debug(f"대화 요약(belief) 실패(무시): {e}")
        return out

    # ─── 대화(세션) CRUD ──────────────────────────────────────────────────────
    def create_conversation(self, title: Optional[str] = None) -> str:
        """새 대화 생성 → conversation_id(uuid hex) 반환."""
        cid = uuid.uuid4().hex
        now = datetime.now().isoformat()
        try:
            self.conn.execute("""
                INSERT INTO conversations (id, title, created_at, updated_at, archived)
                VALUES (?, ?, ?, ?, 0)
            """, (cid, title or "새 대화", now, now))
            self.conn.commit()
        except Exception as e:
            logger.error(f"대화 생성 실패: {e}")
        return cid

    def list_conversations(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        """대화 목록(최근 갱신순). include_archived=False 면 활성만."""
        try:
            cursor = self.conn.cursor()
            if include_archived:
                cursor.execute("""
                    SELECT id, title, created_at, updated_at, archived
                    FROM conversations ORDER BY updated_at DESC
                """)
            else:
                cursor.execute("""
                    SELECT id, title, created_at, updated_at, archived
                    FROM conversations WHERE archived = 0 ORDER BY updated_at DESC
                """)
            return [{
                "id": r["id"], "title": r["title"],
                "created_at": r["created_at"], "updated_at": r["updated_at"],
                "archived": bool(r["archived"]),
            } for r in cursor.fetchall()]
        except Exception as e:
            logger.error(f"대화 목록 조회 실패: {e}")
            return []

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        """단일 대화 메타 조회(없으면 None)."""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT id, title, created_at, updated_at, archived
                FROM conversations WHERE id = ?
            """, (conversation_id,))
            r = cursor.fetchone()
            if not r:
                return None
            return {"id": r["id"], "title": r["title"], "created_at": r["created_at"],
                    "updated_at": r["updated_at"], "archived": bool(r["archived"])}
        except Exception as e:
            logger.error(f"대화 조회 실패: {e}")
            return None

    def rename_conversation(self, conversation_id: str, title: str):
        """대화 제목 변경."""
        try:
            self.conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title, datetime.now().isoformat(), conversation_id))
            self.conn.commit()
        except Exception as e:
            logger.error(f"대화 이름변경 실패: {e}")

    def set_archived(self, conversation_id: str, archived: bool):
        """대화 보관(닫기)/복원 — 삭제가 아님(이벤트·belief 보존)."""
        try:
            self.conn.execute(
                "UPDATE conversations SET archived = ?, updated_at = ? WHERE id = ?",
                (1 if archived else 0, datetime.now().isoformat(), conversation_id))
            self.conn.commit()
        except Exception as e:
            logger.error(f"대화 보관상태 변경 실패: {e}")

    def touch_conversation(self, conversation_id: str):
        """대화 updated_at 갱신(메시지 발생 시 — 목록 정렬용)."""
        try:
            self.conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (datetime.now().isoformat(), conversation_id))
            self.conn.commit()
        except Exception as e:
            logger.debug(f"touch_conversation 실패(무시): {e}")

    def delete_conversation(self, conversation_id: str):
        """대화 완전 삭제 (ORC-909). **자식 → 부모 순서**로 지운다.

        P0-3 수정: 예전에는 `beliefs:` 와 `session_start_time:` 만 지워서
        `desires:` / `intention:` KV 와 경로 좌표가 **영구히 남았다.** 같은 자리에서
        `clear_beliefs` 는 셋 다 지우고 있어 두 경로가 서로 다른 말을 하고 있었다.

        의도 표·이벤트·기억과 `intention:` KV 는 IntentionStore 가 소유하므로(ORC-903)
        **가장 먼저** 그쪽에 위임한다 — 부모를 먼저 지우면 자식이 고아가 된다.
        """
        try:
            # 1~4a. 의도 기억 → 이벤트 → 의도 → intention KV (Store 소유)
            if self._intention_store is not None:
                self._intention_store.delete_conversation(conversation_id)

            # 4b. 나머지 세션 상태 키. LIKE 가 아니라 정확한 키 4개다 —
            #     'beliefs:abc' 로 'beliefs:abc-2' 를 지우는 사고를 막는다.
            keys = [f"beliefs:{conversation_id}",
                    f"desires:{conversation_id}",
                    f"session_start_time:{conversation_id}"]
            if self._intention_store is None:
                keys.append(f"intention:{conversation_id}")
            self.conn.execute(
                "DELETE FROM session_state WHERE key IN (%s)" % ",".join("?" * len(keys)),
                keys)

            # 5. 경로 좌표 — 본문이 사라지면 [[ROUTE:id]] 열쇠도 사라져 고아가 된다
            self.conn.execute("DELETE FROM route_geometries WHERE conversation_id = ?",
                              (conversation_id,))

            # 6. 대화 이벤트 → 대화 행 (부모가 마지막)
            self.conn.execute("DELETE FROM conversation_events WHERE conversation_id = ?",
                              (conversation_id,))
            self.conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            self.conn.commit()
        except Exception as e:
            logger.error(f"대화 삭제 실패: {e}")

    def close(self):
        """데이터베이스 연결 종료"""
        if self.conn:
            self.conn.close()
            self.conn = None
            logger.info("대화 상태 추적기 연결 종료")


