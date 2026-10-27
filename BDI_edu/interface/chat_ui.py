# 최종수정 2025-10-06, 21:13

# --- Python 3.10+ 호환성 패치 ---
import collections, collections.abc
for name in ["Hashable","Iterable","Iterator","Mapping","MutableMapping"]:
    if not hasattr(collections, name):
        setattr(collections, name, getattr(collections.abc, name))

# FastAPI
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator, EmailStr
import logging
import os
import sqlite3
import hashlib
import secrets
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List

# 내부 로직 import
from .bdi_flow_components import BDIFlowOrchestrator
from .nl_to_neo_query import NEOQueryRAG
from ._layout_shared import inject_topbar
from belief.neo_kb_loader import NEOKBLoader
from belief.state_manager import StateManager

# === 전역 설정 (.env 기반) ===
from config.settings import settings

# 로깅 설정 — DEBUG 스위치, 콘솔 + 파일 저장
_log_level = logging.DEBUG if settings.debug else logging.INFO
_log_format = "[%(asctime)s] %(levelname)s [%(name)s] %(message)s"
_date_format = "%Y-%m-%d %H:%M:%S"

_handlers: list[logging.Handler] = [logging.StreamHandler()]
try:
    import time as _time
    from logging.handlers import TimedRotatingFileHandler

    class _SafeTimedRotatingFileHandler(TimedRotatingFileHandler):
        """다른 프로세스(예: 중복 실행된 BDI_edu)가 bdi.log 를 잠그면 자정 롤오버
        rename 이 WinError 32 로 실패한다. 그대로 두면 rolloverAt 이 갱신되지 않아
        로그 한 줄마다 롤오버를 재시도→실패→트레이스백을 반복(도배)하므로, 실패 시
        현재 파일을 계속 쓰고 재시도를 다음 주기로 미뤄 조용히 넘어간다."""
        def doRollover(self):  # noqa: N802
            try:
                super().doRollover()
            except OSError:
                if self.stream is None:
                    self.stream = self._open()
                self.rolloverAt = self.computeRollover(int(_time.time()))

    _app_log = _SafeTimedRotatingFileHandler(
        settings.log_dir / "bdi.log", when="midnight", backupCount=14, encoding="utf-8"
    )
    _app_log.setLevel(_log_level)
    _handlers.append(_app_log)

    _err_log = logging.FileHandler(settings.log_dir / "error.log", encoding="utf-8")
    _err_log.setLevel(logging.ERROR)
    _handlers.append(_err_log)
except Exception as _log_err:  # 파일 로그 실패 시 콘솔만 사용
    print(f"[warning] 파일 로깅 초기화 실패: {_log_err}")

logging.basicConfig(
    level=_log_level,
    format=_log_format,
    datefmt=_date_format,
    handlers=_handlers,
    force=True,
)
logger = logging.getLogger(__name__)
logger.info(
    f"BDI_edu 서버 시작 — debug={settings.debug}, readonly={settings.readonly_protect}, "
    f"log_dir={settings.log_dir}"
)

# 외부 라이브러리 로그 레벨 조정 (노이즈 줄이기)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

# ==== 간단한 학생/사용자 관리용 DB & 인증 ====
# 경로는 settings 한 곳에서 — 다른 라우트(accounts·admin·home·pdf)가 보는 파일과 같다.
DB_PATH = str(settings.main_db_path)
STUDENTS_DB_DIR = str(settings.students_db_dir)

# students 디렉터리 생성
os.makedirs(STUDENTS_DB_DIR, exist_ok=True)

from . import accounts  # noqa: E402  — 저장소 키(users.storage_key)·관리자 판정


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_student_db_path(email: str) -> str:
    """학생별 개인 DB 파일 경로 반환 — users.storage_key 로 만든다(accounts 참고).
    예전엔 '@'·'.' 만 '_' 로 바꿔 서로 다른 계정이 같은 파일을 썼다(감사)."""
    return str(accounts.student_db_path(email))


def get_student_db_connection(email: str):
    """학생별 개인 DB 연결 반환"""
    db_path = get_student_db_path(email)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_student_db(email: str):
    """학생별 개인 DB 초기화 (테이블 생성)"""
    conn = get_student_db_connection(email)
    try:
        # 대화 이력 테이블
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                intention TEXT,
                topic TEXT
            )
            """
        )
        
        # 학습 이력 테이블
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS learning_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL,
                question_count INTEGER DEFAULT 0,
                correct_count INTEGER DEFAULT 0,
                last_question TEXT,
                last_answer TEXT,
                last_updated TEXT NOT NULL
            )
            """
        )
        
        # BDI 상태 테이블
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bdi_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                belief_data TEXT,
                desire_data TEXT,
                intention_data TEXT,
                last_updated TEXT NOT NULL
            )
            """
        )

        # 단원별 학습 진행 테이블 (한국사능력검정시험 단원)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS unit_progress (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                unit_id       TEXT NOT NULL,
                unit_name     TEXT NOT NULL,
                study_count   INTEGER DEFAULT 0,
                quiz_count    INTEGER DEFAULT 0,
                correct_count INTEGER DEFAULT 0,
                mastery_level TEXT DEFAULT 'unknown',
                last_studied  TEXT,
                last_updated  TEXT NOT NULL,
                UNIQUE(unit_id)
            )
            """
        )

        # 퀴즈/문제 이력 테이블
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quiz_history (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                unit_id        TEXT,
                unit_name      TEXT,
                question       TEXT NOT NULL,
                user_answer    TEXT,
                correct_answer TEXT,
                is_correct     INTEGER,
                score          REAL,
                feedback       TEXT,
                timestamp      TEXT NOT NULL
            )
            """
        )

        # 진단평가 세션 (한 번의 진단 시도 = 한 행)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS diagnostic_sessions (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                mode         TEXT NOT NULL,                       -- 'real'(실전) | 'measure'(수준측정)
                level        TEXT NOT NULL DEFAULT 'simhwa',      -- 'simhwa'(심화) | 'gibon'(기본)
                status       TEXT NOT NULL DEFAULT 'in_progress', -- in_progress|paused|completed|abandoned
                questions    TEXT NOT NULL,                       -- JSON: 생성된 문항(정답/해설 포함, 서버 보관)
                answers      TEXT,                                -- JSON: {idx: user_answer}
                time_limit_s INTEGER,                             -- 실전 전용(측정은 NULL)
                started_at   TEXT NOT NULL,
                finished_at  TEXT,
                elapsed_s    INTEGER DEFAULT 0,
                est_grade    INTEGER,                             -- 산출 급수 1~6 (0=미달)
                raw_score    REAL,
                last_updated TEXT NOT NULL
            )
            """
        )

        # 진단 산출 단원 숙련도 (세션별 단원별 1행) — Belief 1차 근거
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS diagnostic_mastery (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                unit_id    INTEGER NOT NULL,
                n_items    INTEGER NOT NULL,
                n_correct  INTEGER NOT NULL,
                mastery    REAL NOT NULL,                         -- 0~100 점추정
                ci_low     REAL NOT NULL,
                ci_high    REAL NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, unit_id)
            )
            """
        )

        # 오답/오개념 맵 (Belief 약점 패턴). session_id NULL → 추후 채팅 오답 누적
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS misconception_map (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id     INTEGER,
                unit_id        INTEGER NOT NULL,
                question       TEXT NOT NULL,
                user_answer    TEXT,
                correct_answer TEXT,
                q_type         TEXT,
                misconception  TEXT,
                created_at     TEXT NOT NULL
            )
            """
        )

        # 학습 목표 (활성 목표 = status='active' 1행)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS student_goals (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                target_grade INTEGER NOT NULL,                    -- 목표 급수 1~6
                exam_date    TEXT,                                -- 시험일 ISO date (선택)
                session_goal TEXT,                                -- 세션 목표 (예약)
                status       TEXT NOT NULL DEFAULT 'active',      -- active|achieved|archived
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            )
            """
        )

        # 필기 모드 — 에이전트/단원별 메모 (agent_key: 'overview' 또는 단원 '1'~'7')
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notes (
                agent_key  TEXT PRIMARY KEY,
                content    TEXT,
                updated_at TEXT
            )
            """
        )

        # 간격 반복(spaced repetition) 자리만 확보 — 우선순위 1 미사용
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS review_queue (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                unit_id       INTEGER NOT NULL,
                item_ref      TEXT,
                due_at        TEXT,
                interval_days INTEGER DEFAULT 0,
                ease          REAL DEFAULT 2.5,
                reps          INTEGER DEFAULT 0,
                created_at    TEXT,
                last_updated  TEXT
            )
            """
        )

        conn.commit()
        logger.info(f"학생 DB 초기화 완료: {email}")
    finally:
        conn.close()


def init_user_table():
    """학생/사용자 정보를 저장할 테이블 초기화"""
    conn = get_db_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                full_name TEXT,
                hashed_password TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_tokens (
                token TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        # users.storage_key — 더하기만 하는 멱등 마이그레이션. 기존 계정은 옛 경로 그대로의 키로 채운다.
        try:
            accounts.migrate_storage_keys(conn)
        except sqlite3.Error as e:
            logger.error(f"users.storage_key 마이그레이션 실패(옛 규칙 경로로 계속): {e}")
    finally:
        conn.close()


def hash_password(password: str) -> str:
    """bcrypt 해시 (work factor 기본 12)"""
    import bcrypt
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, stored: str) -> bool:
    import bcrypt
    try:
        # bcrypt 해시인 경우
        if stored.startswith("$2"):
            return bcrypt.checkpw(password.encode("utf-8"), stored.encode("utf-8"))
        # 레거시 SHA256 해시 (마이그레이션 호환)
        salt, digest = stored.split("$", 1)
        check = hashlib.sha256((salt + password).encode("utf-8")).hexdigest()
        return secrets.compare_digest(check, digest)
    except (ValueError, Exception):
        return False


# 인메모리 토큰 저장소: token -> (email, created_at)
TOKEN_TTL_HOURS = 24
active_tokens: Dict[str, tuple] = {}  # token -> (email, datetime)


def create_token(email: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    active_tokens[token] = (email, now)
    # DB에도 저장 (서버 재시작 후 복원 가능)
    try:
        conn = get_db_connection()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO user_tokens (token, email, created_at) VALUES (?, ?, ?)",
                (token, email, now.isoformat())
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"토큰 DB 저장 실패: {e}")
    return token


def _is_token_expired(created_at) -> bool:
    """토큰 만료 여부 확인 (24시간 TTL)"""
    from datetime import timedelta
    if isinstance(created_at, str):
        created_at = datetime.fromisoformat(created_at)
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - created_at > timedelta(hours=TOKEN_TTL_HOURS)


def get_email_from_token(token: str) -> Optional[str]:
    # 인메모리 우선 조회
    if token in active_tokens:
        email, created_at = active_tokens[token]
        if _is_token_expired(created_at):
            del active_tokens[token]
            logger.info(f"토큰 만료: {email}")
            return None
        return email
    # 서버 재시작 후 DB에서 복원
    try:
        conn = get_db_connection()
        try:
            cur = conn.execute("SELECT email, created_at FROM user_tokens WHERE token = ?", (token,))
            row = cur.fetchone()
            if row:
                if _is_token_expired(row["created_at"]):
                    conn.execute("DELETE FROM user_tokens WHERE token = ?", (token,))
                    conn.commit()
                    logger.info(f"만료 토큰 DB 삭제: {row['email']}")
                    return None
                active_tokens[token] = (row["email"], datetime.fromisoformat(row["created_at"]))
                return row["email"]
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"토큰 DB 조회 실패: {e}")
    return None


def _require_user(authorization: Optional[str]) -> str:
    """사용자는 Bearer 토큰에서만 — 없거나 만료면 401.
    예전엔 토큰이 없거나 24시간이 지나 만료돼도 body 의 user_id 를 그대로 믿어, 아무 이메일이나 적으면 그 사람의
    목표·숙련도를 읽고 그 사람 DB 에 대화·Belief 를 쓸 수 있었다(감사)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다. 다시 로그인해 주세요.")
    email = get_email_from_token(authorization.split(" ", 1)[1].strip())
    if not email:
        raise HTTPException(status_code=401, detail="로그인이 만료되었습니다. 다시 로그인해 주세요.")
    return email


# DB 테이블 초기화
init_user_table()

# 전역 상태 관리 (학생별 BDI 상태)
user_sessions: Dict[str, StateManager] = {}
conversation_history: Dict[str, List[Dict[str, str]]] = {}

# FastAPI 앱 객체
app = FastAPI(title="BDI Tutor Chat", version="1.0.0")

# CORS 미들웨어
_cors_origins = os.getenv("CORS_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 전역 예외 핸들러 (네트워크 오류 대신 JSON 응답)
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"[전역 예외] {request.method} {request.url.path} → {type(exc).__name__}: {exc}")
    return JSONResponse(status_code=500, content={"success": False, "error": str(exc)})

# 정적 파일 서빙 (로컬 JS 라이브러리)
_static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.isdir(_static_dir):
    app.mount("/static", StaticFiles(directory=_static_dir), name="static")

# 관리자(프롬프트/DB) 라우트 등록
from .admin_routes import router as admin_router  # noqa: E402
from .home_routes import router as home_router  # noqa: E402
from .pdf_routes import router as pdf_router  # noqa: E402
from .diagnostic_routes import router as diagnostic_router  # noqa: E402
from .textbook_routes import router as textbook_router  # noqa: E402
from .textbook_book_routes import router as textbook_book_router  # noqa: E402
app.include_router(admin_router)
app.include_router(home_router)
app.include_router(pdf_router)
app.include_router(diagnostic_router)
app.include_router(textbook_router)
app.include_router(textbook_book_router)

# ==== 헬퍼 함수 ====
def get_user_state(user_id: str = "default") -> StateManager:
    """사용자별 상태 관리자 반환"""
    if user_id not in user_sessions:
        user_sessions[user_id] = StateManager()
        conversation_history[user_id] = []
        logger.info(f"새 사용자 세션 생성: {user_id}")
    return user_sessions[user_id]

def get_conversation_context(user_id: str, max_history: int = 3) -> str:
    """사용자의 대화 이력을 컨텍스트로 반환 (DB에서 로드)"""
    # user_id가 이메일인 경우 DB에서 로드
    if "@" in user_id and user_id != "default":
        try:
            conn = get_student_db_connection(user_id)
            try:
                cur = conn.execute(
                    "SELECT question, answer FROM conversations "
                    "WHERE intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study') "
                    "ORDER BY id DESC LIMIT ?",
                    (max_history,)
                )
                rows = cur.fetchall()
                context_parts = []
                for row in reversed(rows):  # 오래된 것부터
                    if row["question"]:
                        context_parts.append(f"이전 질문: {row['question']}")
                    if row["answer"]:
                        context_parts.append(f"이전 답변: {row['answer'][:100]}...")
                return "\n".join(context_parts) if context_parts else ""
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"DB에서 대화 이력 로드 실패 ({user_id}): {str(e)}")
    
    # 인메모리 fallback
    if user_id not in conversation_history:
        return ""
    
    history = conversation_history[user_id][-max_history:]
    context_parts = []
    
    for entry in history:
        if entry.get("question"):
            context_parts.append(f"이전 질문: {entry['question']}")
        if entry.get("answer"):
            context_parts.append(f"이전 답변: {entry['answer'][:100]}...")
    
    return "\n".join(context_parts) if context_parts else ""

def add_to_conversation_history(user_id: str, question: str, answer: str, intention: str = None, topic: str = None):
    """대화 이력에 추가 (DB에 저장)"""
    timestamp = datetime.now(timezone.utc).isoformat()
    
    # user_id가 이메일인 경우 DB에 저장
    if "@" in user_id and user_id != "default":
        try:
            # DB가 없으면 먼저 초기화
            student_db_path = get_student_db_path(user_id)
            if not os.path.exists(student_db_path):
                logger.info(f"학생 DB가 없어서 생성: {user_id}")
                init_student_db(user_id)
            
            conn = get_student_db_connection(user_id)
            try:
                # 테이블이 있는지 확인
                cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='conversations'")
                if not cur.fetchone():
                    logger.warning(f"conversations 테이블이 없어서 재생성: {user_id}")
                    init_student_db(user_id)
                    conn = get_student_db_connection(user_id)  # 재연결
                
                conn.execute(
                    "INSERT INTO conversations (question, answer, timestamp, intention, topic) VALUES (?, ?, ?, ?, ?)",
                    (question, answer, timestamp, intention, topic)
                )
                conn.commit()
                logger.info(f"대화 이력 DB 저장 완료: {user_id} - 질문: {question[:50]}...")
            finally:
                conn.close()
        except Exception as e:
            logger.error(f"DB에 대화 이력 저장 실패 ({user_id}): {str(e)}", exc_info=True)
    
    # 인메모리에도 저장 (호환성)
    if user_id not in conversation_history:
        conversation_history[user_id] = []
    
    conversation_history[user_id].append({
        "question": question,
        "answer": answer,
        "timestamp": timestamp
    })
    
    # 최대 10개까지만 유지 (인메모리)
    if len(conversation_history[user_id]) > 10:
        conversation_history[user_id] = conversation_history[user_id][-10:]

def save_learning_history(user_id: str, topic: str, question: str, answer: str, is_correct: bool = None):
    """학습 이력 저장"""
    if "@" not in user_id or user_id == "default":
        return
    
    try:
        conn = get_student_db_connection(user_id)
        try:
            # 기존 학습 이력 확인
            cur = conn.execute("SELECT * FROM learning_history WHERE topic = ?", (topic,))
            existing = cur.fetchone()
            
            timestamp = datetime.now(timezone.utc).isoformat()
            
            if existing:
                # 업데이트
                new_question_count = existing["question_count"] + 1
                new_correct_count = existing["correct_count"] + (1 if is_correct else 0)
                conn.execute(
                    """UPDATE learning_history 
                       SET question_count = ?, correct_count = ?, 
                           last_question = ?, last_answer = ?, last_updated = ?
                       WHERE topic = ?""",
                    (new_question_count, new_correct_count, question, answer, timestamp, topic)
                )
            else:
                # 새로 생성
                conn.execute(
                    """INSERT INTO learning_history 
                       (topic, question_count, correct_count, last_question, last_answer, last_updated)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (topic, 1, 1 if is_correct else 0, question, answer, timestamp)
                )
            
            conn.commit()
            logger.info(f"학습 이력 저장 완료: {user_id} - {topic}")
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"학습 이력 저장 실패 ({user_id}): {str(e)}")

# ===== 한국사능력검정시험 단원 체계 =====

UNIT_KEYWORDS = {
    "1": {
        "name": "선사시대와 국가의 형성",
        "keywords": ["구석기", "신석기", "청동기", "철기", "고조선", "단군",
                     "부여", "동예", "옥저", "삼한", "선사", "빗살무늬", "비파형동검",
                     "세형동검", "고인돌", "반달돌칼", "위만조선", "한사군"]
    },
    "2": {
        "name": "고대 국가의 발전",
        "keywords": ["고구려", "백제", "신라", "가야", "삼국", "통일신라", "남북국",
                     "발해", "을지문덕", "광개토대왕", "장수왕", "살수대첩", "계백",
                     "김유신", "원효", "의상", "불국사", "석굴암", "황산벌", "나당연합",
                     "진흥왕", "근초고왕", "호족", "선종", "골품제", "화랑도"]
    },
    "3": {
        "name": "고려의 성립과 변천",
        "keywords": ["고려", "왕건", "광종", "성종", "무신", "무신정권", "최씨",
                     "거란", "여진", "금", "몽골", "원", "공민왕", "강감찬",
                     "귀주대첩", "팔만대장경", "직지심체요절", "고려청자",
                     "삼별초", "강화도천도", "과거제", "음서", "전시과", "노비안검법",
                     "신돈", "홍건적", "왜구", "이성계"]
    },
    "4": {
        "name": "조선의 성립과 발전",
        "keywords": ["조선", "이성계", "정도전", "태종", "세종", "훈민정음", "한글",
                     "사림", "훈구", "사화", "붕당", "임진왜란", "이순신", "한산도",
                     "행주대첩", "병자호란", "인조", "실학", "탕평", "영조", "정조",
                     "수원화성", "규장각", "경국대전", "6조직계제", "의정부서사제",
                     "장영실", "측우기", "혼천의", "훈요10조"]
    },
    "5": {
        "name": "국제 질서의 변동과 근대 국가 수립 운동",
        "keywords": ["흥선대원군", "병인양요", "신미양요", "강화도", "척화비", "개항",
                     "강화도조약", "갑신정변", "동학농민운동", "전봉준", "갑오개혁",
                     "을미사변", "아관파천", "독립협회", "대한제국", "을사조약",
                     "통리기무아문", "별기군", "임오군란", "김옥균", "개화파",
                     "고종", "명성황후", "민씨", "헤이그밀사"]
    },
    "6": {
        "name": "일제 강점과 민족 운동의 전개",
        "keywords": ["한일합방", "경술국치", "3.1운동", "삼일운동", "만세운동",
                     "임시정부", "독립운동", "안중근", "윤봉길", "이봉창", "김구",
                     "청산리", "봉오동", "홍범도", "신간회", "물산장려", "조선어학회",
                     "토지조사사업", "산미증식계획", "징용", "징병", "위안부",
                     "광주학생운동", "6.10만세운동", "의열단", "김원봉"]
    },
    "7": {
        "name": "대한민국의 발전",
        "keywords": ["광복", "해방", "미소군정", "6.25", "한국전쟁", "인천상륙작전",
                     "휴전", "4.19혁명", "5.16", "박정희", "유신", "민주화운동",
                     "5.18광주", "6월항쟁", "경제발전", "새마을운동", "대한민국",
                     "이승만", "장면", "전두환", "노태우", "분단", "38선"]
    }
}

def detect_unit_from_topic(text: str) -> tuple:
    """텍스트에서 한국사능력검정 단원 감지. 반환: (unit_id, unit_name) 또는 (None, None)"""
    if not text:
        return (None, None)
    text_lower = text.lower()

    # 1. "N단원" 패턴 우선 매칭 (사용자가 명시적으로 단원 번호를 지정한 경우)
    m = _re.search(r'(\d)\s*단원', text_lower)
    if m:
        uid = m.group(1)
        if uid in UNIT_KEYWORDS:
            return (uid, UNIT_KEYWORDS[uid]["name"])

    # 2. 키워드 매칭
    for unit_id, info in UNIT_KEYWORDS.items():
        if any(kw in text_lower for kw in info["keywords"]):
            return (unit_id, info["name"])
    return (None, None)

def _calc_mastery_level(quiz_count: int, correct_count: int) -> str:
    """정답률로 숙련도 계산"""
    if quiz_count == 0:
        return "unknown"
    ratio = correct_count / quiz_count
    if ratio >= 0.8:
        return "excellent"
    elif ratio >= 0.6:
        return "good"
    elif ratio >= 0.4:
        return "fair"
    else:
        return "weak"

def save_unit_progress(user_id: str, unit_id: str, unit_name: str,
                       is_quiz: bool = False, is_correct: bool = None):
    """단원별 학습 진행 저장/업데이트"""
    if "@" not in user_id or user_id == "default":
        return
    try:
        timestamp = datetime.now(timezone.utc).isoformat()
        conn = get_student_db_connection(user_id)
        try:
            cur = conn.execute("SELECT * FROM unit_progress WHERE unit_id = ?", (unit_id,))
            existing = cur.fetchone()
            if existing:
                new_study = existing["study_count"] + (0 if is_quiz else 1)
                new_quiz = existing["quiz_count"] + (1 if is_quiz else 0)
                new_correct = existing["correct_count"] + (1 if is_quiz and is_correct else 0)
                mastery = _calc_mastery_level(new_quiz, new_correct)
                conn.execute(
                    """UPDATE unit_progress
                       SET study_count=?, quiz_count=?, correct_count=?,
                           mastery_level=?, last_studied=?, last_updated=?
                       WHERE unit_id=?""",
                    (new_study, new_quiz, new_correct, mastery, timestamp, timestamp, unit_id)
                )
            else:
                study = 0 if is_quiz else 1
                quiz = 1 if is_quiz else 0
                correct = 1 if (is_quiz and is_correct) else 0
                mastery = _calc_mastery_level(quiz, correct)
                conn.execute(
                    """INSERT INTO unit_progress
                       (unit_id, unit_name, study_count, quiz_count, correct_count,
                        mastery_level, last_studied, last_updated)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (unit_id, unit_name, study, quiz, correct, mastery, timestamp, timestamp)
                )
            conn.commit()
            logger.info(f"단원 진행 저장: {user_id} - {unit_id} {unit_name}")
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"단원 진행 저장 실패 ({user_id}): {str(e)}")

def save_quiz_result(user_id: str, unit_id: str, unit_name: str,
                     question: str, user_answer: str, correct_answer: str,
                     is_correct: bool, score: float, feedback: str):
    """퀴즈 채점 결과를 quiz_history에 저장하고 unit_progress 업데이트"""
    if "@" not in user_id or user_id == "default":
        return
    try:
        timestamp = datetime.now(timezone.utc).isoformat()
        conn = get_student_db_connection(user_id)
        try:
            conn.execute(
                """INSERT INTO quiz_history
                   (unit_id, unit_name, question, user_answer, correct_answer,
                    is_correct, score, feedback, timestamp)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (unit_id, unit_name, question, user_answer, correct_answer,
                 1 if is_correct else 0, score, feedback, timestamp)
            )
            conn.commit()
            logger.info(f"퀴즈 이력 저장: {user_id} - 정답={is_correct}")
        finally:
            conn.close()
        # unit_progress도 함께 업데이트
        if unit_id:
            save_unit_progress(user_id, unit_id, unit_name or "미분류",
                               is_quiz=True, is_correct=is_correct)
    except Exception as e:
        logger.error(f"퀴즈 결과 저장 실패 ({user_id}): {str(e)}")

def get_unit_progress_summary(user_id: str) -> dict:
    """단원별 학습 현황 반환"""
    if "@" not in user_id or user_id == "default":
        return {"units": [], "weak_units": [], "next_recommended": None}
    try:
        conn = get_student_db_connection(user_id)
        try:
            cur = conn.execute(
                "SELECT unit_id, unit_name, study_count, quiz_count, correct_count, "
                "mastery_level, last_studied FROM unit_progress ORDER BY unit_id"
            )
            rows = cur.fetchall()
            units = [dict(r) for r in rows]
        finally:
            conn.close()

        studied_ids = {u["unit_id"] for u in units}
        all_units = [
            {"unit_id": uid, "unit_name": info["name"], "study_count": 0,
             "quiz_count": 0, "correct_count": 0, "mastery_level": "unknown", "last_studied": None}
            for uid, info in UNIT_KEYWORDS.items() if uid not in studied_ids
        ]
        all_units = sorted(units + all_units, key=lambda x: x["unit_id"])

        weak_units = [u for u in units if u["mastery_level"] in ("weak", "fair")]
        # 다음 추천 단원: 취약 단원이 있으면 가장 오래된 취약 단원, 없으면 아직 안 한 단원
        next_rec = None
        if weak_units:
            next_rec = weak_units[0]["unit_id"]
        else:
            for uid in sorted(UNIT_KEYWORDS.keys()):
                if uid not in studied_ids:
                    next_rec = uid
                    break

        return {
            "units": all_units,
            "weak_units": [u["unit_id"] for u in weak_units],
            "next_recommended": next_rec
        }
    except Exception as e:
        logger.error(f"단원 현황 조회 실패 ({user_id}): {str(e)}")
        return {"units": [], "weak_units": [], "next_recommended": None}


def _substitute_atom(atom, bindings):
    """Atom의 변수를 바인딩 값으로 대체 (bdi_flow_components에서 import)"""
    new_args = []
    for arg in atom.arguments:
        if hasattr(arg, 'name'):
            var_name = arg.name
            new_args.append(bindings.get(var_name, arg) if isinstance(bindings, dict) else arg)
        else:
            new_args.append(arg)
    return type('Atom', (), {'predicate': atom.predicate, 'arguments': new_args})()


def load_student_conversation_history(email: str, limit: int = 50):
    """학생의 대화 이력을 DB에서 로드하여 인메모리에 복원"""
    if "@" not in email:
        return
    
    try:
        conn = get_student_db_connection(email)
        try:
            cur = conn.execute(
                "SELECT question, answer, timestamp FROM conversations "
                "WHERE intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study') "
                "ORDER BY id DESC LIMIT ?",
                (limit,)
            )
            rows = cur.fetchall()
            
            if email not in conversation_history:
                conversation_history[email] = []
            
            # 최신 것부터 추가 (역순)
            for row in reversed(rows):
                conversation_history[email].append({
                    "question": row["question"],
                    "answer": row["answer"],
                    "timestamp": row["timestamp"]
                })
            
            logger.info(f"학생 대화 이력 로드 완료: {email} ({len(rows)}개)")
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"학생 대화 이력 로드 실패 ({email}): {str(e)}")


def analyze_question_type(question: str) -> str:
    """질문 유형 분석"""
    question_lower = question.lower()
    if any(word in question_lower for word in ["언제", "몇 년", "년도"]):
        return "temporal"
    elif any(word in question_lower for word in ["누구", "누가", "인물"]):
        return "person"
    elif any(word in question_lower for word in ["왜", "원인", "이유"]):
        return "causal"
    elif any(word in question_lower for word in ["어떻게", "방법", "과정"]):
        return "process"
    else:
        return "general"

import re as _re

# 반드시 학습 가이드로 처리할 강한 구문
STRONG_GUIDANCE_PHRASES = [
    "어디서부터", "어디부터", "뭐부터", "무엇부터", "처음인데", "처음이라",
    "어떻게 공부", "어디서 시작", "한국사 공부", "한능검 공부",
    "시험 준비", "커리큘럼", "무슨 단원부터", "몇 단원부터",
    "뭐부터 해야", "무엇을 공부", "뭘 공부", "목차", "단원 목차",
    "단원별 내용", "공부 순서", "학습 순서", "단원 소개",
    # 학습 현황/수준 확인
    "학습 현황", "학습현황", "내 수준", "내 진도",
    "어떤 질문", "무슨 질문", "질문을 할 수", "질문할 수",
]

# 테스트/퀴즈 의도로 분류해야 하는 키워드 (가이드에서 제외)
_QUIZ_INTENT_KEYWORDS = [
    "테스트", "모의 테스트", "실력 테스트", "현재 실력", "실전 테스트",
    "실전 모의", "한능검 실전", "내 실력", "실력 확인", "실력 점검",
    "시험 봐", "시험 보", "모의고사",
]

# 단독으로 등장하면 가이드로 볼 수 있는 약한 신호 (짧은 질문에서만)
WEAK_GUIDANCE_KEYWORDS = ["공부", "학습", "입문", "가이드", "추천", "순서", "계획"]


def _is_quiz_intent(question: str) -> bool:
    """테스트/퀴즈 의도인지 확인"""
    q = question.lower()
    return any(kw in q for kw in _QUIZ_INTENT_KEYWORDS)


def is_study_guidance_question(question: str) -> bool:
    """학습 방향/순서 관련 질문인지 확인 (퀴즈/테스트 의도 및 구체적 단원 질문은 제외)"""
    q = question.lower()

    # 테스트/퀴즈 의도 → 가이드 아님 (BDI 오케스트레이터가 quiz로 처리)
    if _is_quiz_intent(q):
        return False

    # 특정 단원 번호 언급 → 구체적 내용 질문이므로 가이드 아님
    if _re.search(r'\d+\s*단원', q):
        return False

    # 강한 구문이 있으면 확실히 가이드
    if any(phrase in q for phrase in STRONG_GUIDANCE_PHRASES):
        return True

    # 약한 신호는 짧고 한국사 고유명사가 없을 때만 가이드로 처리
    if any(kw in q for kw in WEAK_GUIDANCE_KEYWORDS) and len(q.strip()) <= 20:
        return True

    return False


_UNIT_LIST_TEXT = (
    "**📚 한국사능력검정시험 단원 목차:**\n"
    "1️⃣ **선사시대와 국가의 형성** — 구석기, 신석기, 고조선\n"
    "2️⃣ **고대 국가의 발전** — 삼국시대, 통일신라, 발해\n"
    "3️⃣ **고려의 성립과 변천** — 고려 건국, 무신정권, 원 간섭기\n"
    "4️⃣ **조선의 성립과 발전** — 조선 건국, 임진왜란, 실학\n"
    "5️⃣ **근대 국가 수립 운동** — 개항, 갑신정변, 동학농민운동\n"
    "6️⃣ **일제 강점과 민족 운동** — 3.1운동, 임시정부, 독립운동\n"
    "7️⃣ **대한민국의 발전** — 광복, 6.25전쟁, 민주화\n"
)

_TOC_KEYWORDS = ["목차", "단원 목차", "단원별 내용", "단원 소개", "전체 단원"]


def generate_study_guidance_response(user_id: str, question: str = "") -> str:
    """학습 가이드 응답 생성 (진도 기반 개인화)"""
    progress = get_unit_progress_summary(user_id)
    units = progress.get("units", [])
    weak_units = progress.get("weak_units", [])
    next_rec_id = progress.get("next_recommended")

    # "목차" 요청인지 확인
    is_toc_request = any(kw in question for kw in _TOC_KEYWORDS)

    # 신규 학생 (학습 이력 없음)
    has_history = any(u.get("study_count", 0) > 0 or u.get("quiz_count", 0) > 0 for u in units)
    if not has_history:
        return (
            "한국사능력검정시험은 7개 단원으로 구성되어 있습니다. "
            "처음이라면 **순서대로** 학습하는 것을 권장합니다!\n\n"
            + _UNIT_LIST_TEXT + "\n"
            "먼저 **1단원(선사시대)**부터 시작해보세요! "
            "궁금한 내용을 질문하거나 \"1단원 퀴즈 내줘\"라고 해보세요 📖"
        )

    # 목차 요청이면 단원 목록 + 학습 현황 함께 표시
    response = ""
    if is_toc_request:
        response += _UNIT_LIST_TEXT + "\n---\n\n"

    # 진도가 있는 학생: 개인화된 응답
    response += "학습 현황을 분석해드릴게요!\n\n"
    mastery_label = {"excellent": "⭐⭐⭐ 우수", "good": "⭐⭐ 양호", "fair": "⭐ 보통", "weak": "⚠️ 취약", "unknown": "❓ 미평가"}
    studied = [u for u in units if u.get("study_count", 0) > 0 or u.get("quiz_count", 0) > 0]
    if studied:
        response += f"**학습한 단원 ({len(studied)}개):**\n"
        for u in studied:
            label = mastery_label.get(u.get("mastery_level", "unknown"), "❓")
            response += f"  - {u['unit_id']}단원 {u['unit_name']}: {label}\n"

    if weak_units:
        # weak_units는 unit_id 문자열 목록 (예: ["3", "5"])
        names = ", ".join([
            f"{uid}단원 {UNIT_KEYWORDS.get(uid, {}).get('name', uid)}"
            for uid in weak_units
        ])
        response += f"\n**⚠️ 취약 단원:** {names}\n→ 우선 복습이 필요합니다.\n"

    if next_rec_id:
        next_name = UNIT_KEYWORDS.get(next_rec_id, {}).get("name", "")
        response += (
            f"\n**💡 다음 추천 단원:** {next_rec_id}단원 {next_name}\n"
            f"→ \"{next_name}에 대해 알려줘\" 또는 \"퀴즈 내줘\"로 시작해보세요!"
        )

    return response


def assess_user_level(progress_summary: dict) -> dict:
    """DB 학습 현황으로 사용자 수준(초급/중급/고급) 판정.
    반환: {level, label, emoji, description, score(0-100)}
    """
    units = progress_summary.get("units", [])
    studied = [u for u in units if u.get("study_count", 0) > 0 or u.get("quiz_count", 0) > 0]

    total_quizzes  = sum(u.get("quiz_count", 0)   for u in units)
    total_correct  = sum(u.get("correct_count", 0) for u in units)
    excellent_cnt  = sum(1 for u in units if u.get("mastery_level") == "excellent")
    good_cnt       = sum(1 for u in units if u.get("mastery_level") == "good")
    weak_cnt       = sum(1 for u in units if u.get("mastery_level") == "weak")

    # 점수 계산 (0-100)
    score = 0
    score += min(len(studied) * 6, 42)                       # 단원 폭 (최대 42)
    if total_quizzes > 0:
        score += int((total_correct / total_quizzes) * 38)   # 정답률 (최대 38)
    score += excellent_cnt * 4 + good_cnt * 2 - weak_cnt * 2 # 숙련도 보정
    score = max(0, min(score, 100))

    if score < 25 or len(studied) == 0:
        return {"level": "beginner",     "label": "초급", "emoji": "🌱",
                "description": "기초를 다지는 단계", "score": score}
    elif score < 60:
        return {"level": "intermediate", "label": "중급", "emoji": "📘",
                "description": "핵심 개념을 이해하는 단계", "score": score}
    else:
        return {"level": "advanced",     "label": "고급", "emoji": "🏆",
                "description": "심화 학습이 가능한 단계", "score": score}


def generate_suggestions(intention: str, unit_id: Optional[str],
                          progress_summary: dict) -> list:
    """수준(초급/중급/고급)에 맞는 다음 단계 클릭 제안 목록 생성 (최대 4개)"""
    level_info = assess_user_level(progress_summary)
    level = level_info["level"]   # "beginner" | "intermediate" | "advanced"
    suggestions = []

    next_id = str(int(unit_id) + 1) if unit_id and int(unit_id) < 7 else None

    if intention in ("qa", "unknown"):
        if unit_id:
            if level == "beginner":
                suggestions.append({"text": f"📖 {unit_id}단원 개념 다시 읽기",      "action": f"{unit_id}단원 핵심 개념 쉽게 설명해줘"})
                suggestions.append({"text": f"📝 {unit_id}단원 쉬운 퀴즈",           "action": f"{unit_id}단원 쉬운 퀴즈 내줘"})
                suggestions.append({"text": "🔍 더 쉽게 설명해줘",                   "action": "더 쉽고 자세하게 설명해줘"})
                if next_id:
                    suggestions.append({"text": f"➡️ {next_id}단원 맛보기",          "action": f"{next_id}단원 간략히 알려줘"})
            elif level == "intermediate":
                suggestions.append({"text": f"📝 {unit_id}단원 퀴즈 풀기",           "action": f"{unit_id}단원 퀴즈 내줘"})
                suggestions.append({"text": "🔍 더 자세히 알아보기",                 "action": "더 자세히 설명해줘"})
                if next_id:
                    suggestions.append({"text": f"➡️ {next_id}단원으로 이동",        "action": f"{next_id}단원 알려줘"})
                suggestions.append({"text": "👤 핵심 인물 알려줘",                   "action": f"{unit_id}단원 핵심 인물 알려줘"})
            else:  # advanced
                suggestions.append({"text": f"🎯 {unit_id}단원 실전 문제",           "action": f"{unit_id}단원 실전 수준 어려운 문제 내줘"})
                suggestions.append({"text": "🔬 심화 분석 요청",                     "action": "심화 내용으로 자세히 분석해줘"})
                if next_id:
                    suggestions.append({"text": f"⚔️ {unit_id}·{next_id}단원 비교",  "action": f"{unit_id}단원과 {next_id}단원 연계해서 설명해줘"})
                suggestions.append({"text": "📊 시험 핵심 포인트 정리",              "action": f"{unit_id}단원 한능검 출제 포인트 정리해줘"})
        else:
            if level == "beginner":
                suggestions.append({"text": "🚀 1단원부터 차근차근",  "action": "1단원 핵심 개념 쉽게 알려줘"})
                suggestions.append({"text": "📋 전체 단원 목차",       "action": "단원 목차 보여줘"})
                suggestions.append({"text": "✏️ 내 수준 파악하기",     "action": "현재 실력 테스트 해줘"})
            elif level == "intermediate":
                suggestions.append({"text": "📊 학습 현황 확인",       "action": "학습 현황 알려줘"})
                suggestions.append({"text": "⚠️ 취약 단원 복습",       "action": "취약한 단원 알려줘"})
                suggestions.append({"text": "✏️ 실력 테스트",          "action": "현재 실력 테스트 해줘"})
            else:
                suggestions.append({"text": "🎯 실전 모의 테스트",     "action": "한능검 실전 수준 모의 테스트 해줘"})
                suggestions.append({"text": "📊 전 단원 비교 정리",    "action": "7개 단원 핵심 비교 정리해줘"})
                suggestions.append({"text": "🔬 심화 주제 탐구",       "action": "심화 주제로 설명해줘"})

    elif intention == "quiz":
        if unit_id:
            if level == "beginner":
                suggestions.append({"text": "➡️ 비슷한 난이도 다음 문제",            "action": f"{unit_id}단원 비슷한 쉬운 문제 내줘"})
                suggestions.append({"text": f"📖 {unit_id}단원 개념 다시 보기",       "action": f"{unit_id}단원 핵심 개념 다시 알려줘"})
                if next_id:
                    suggestions.append({"text": f"🆕 {next_id}단원 기초 시작",        "action": f"{next_id}단원 기초 알려줘"})
            elif level == "intermediate":
                suggestions.append({"text": "➡️ 다음 문제",                           "action": f"{unit_id}단원 다음 퀴즈 내줘"})
                suggestions.append({"text": f"📖 {unit_id}단원 핵심 정리",            "action": f"{unit_id}단원 핵심 내용 정리해줘"})
                if next_id:
                    suggestions.append({"text": f"🆕 {next_id}단원 시작",             "action": f"{next_id}단원 알려줘"})
            else:
                suggestions.append({"text": "🎯 더 어려운 문제",                      "action": f"{unit_id}단원 어려운 심화 문제 내줘"})
                suggestions.append({"text": "📊 출제 경향 분석",                      "action": f"{unit_id}단원 한능검 출제 경향 알려줘"})
                if next_id:
                    suggestions.append({"text": f"⚔️ {unit_id}·{next_id}단원 연계 문제", "action": f"{unit_id}단원과 {next_id}단원 연계 문제 내줘"})
        else:
            suggestions.append({"text": "➡️ 다음 문제", "action": "다음 문제 내줘"})

    elif intention == "guidance":
        weak_units = progress_summary.get("weak_units", [])
        next_rec = progress_summary.get("next_recommended")
        if weak_units:
            uid = weak_units[0]
            if level == "beginner":
                suggestions.append({"text": f"⚠️ {uid}단원 기초부터 복습",  "action": f"{uid}단원 기초 개념부터 알려줘"})
            else:
                suggestions.append({"text": f"⚠️ {uid}단원 집중 복습",      "action": f"{uid}단원 핵심 내용 정리해줘"})
        if next_rec:
            suggestions.append({"text": f"🚀 {next_rec}단원 시작",           "action": f"{next_rec}단원 알려줘"})
        if level == "advanced":
            suggestions.append({"text": "🎯 실전 모의 테스트",               "action": "한능검 실전 수준 모의 테스트 해줘"})
        else:
            suggestions.append({"text": "📋 전체 단원 목차",                 "action": "단원 목차 보여줘"})
        suggestions.append({"text": "✏️ 실력 테스트",                        "action": "현재 실력 테스트 해줘"})

    elif intention == "incorrect":
        if level == "beginner":
            suggestions.append({"text": "🚀 1단원부터 시작",    "action": "1단원 핵심 개념 쉽게 알려줘"})
            suggestions.append({"text": "📋 단원 목차 보기",    "action": "단원 목차 보여줘"})
        else:
            suggestions.append({"text": "📊 학습 현황 보기",    "action": "학습 현황 알려줘"})
            suggestions.append({"text": "✏️ 실력 테스트",       "action": "현재 실력 테스트 해줘"})
        suggestions.append({"text": "❓ 어떤 걸 물어볼 수 있어?", "action": "어떤 질문을 할 수 있어?"})

    return suggestions[:4]


def is_korean_history_related(question: str) -> bool:
    """한국사 관련 질문인지 확인 (키워드 매칭 + LLM 보조 분류)"""
    question_lower = question.lower()
    q_stripped = question.strip()

    # ── 1순위: 단원 번호 명시 → 무조건 통과 ──────────────────
    if _re.search(r'\d+\s*단원', question_lower):
        return True

    # ── 2순위: 명백히 무관한 주제 → 먼저 차단 ────────────────
    clearly_unrelated = [
        "날씨", "요리", "레시피", "음식 만들기", "프로그래밍", "코딩", "파이썬", "자바",
        "주식", "코인", "암호화폐", "스포츠 경기", "축구 선수", "야구 선수",
        "유튜브", "인스타", "틱톡", "넷플릭스", "드라마 줄거리", "영화 줄거리",
        "게임 공략", "게임 아이템"
    ]
    if any(kw in question_lower for kw in clearly_unrelated):
        return False

    # ── 3순위: 튜터 대화 문맥 패턴 → 통과 ───────────────────
    # 시스템이 생성한 제안 칩이나 자연스러운 학습 대화를 차단하지 않음
    tutor_context_keywords = [
        # 문제/퀴즈 요청
        "문제", "퀴즈", "시험", "테스트", "문항",
        # 설명 요청
        "설명", "알려줘", "알려주세요", "가르쳐", "알고 싶",
        # 계속/다음 요청
        "다음", "계속", "더 알려", "다시", "한 번 더", "이어서",
        # 정리/요약 요청
        "정리", "요약", "핵심", "중요", "포인트",
        # 학습 관련
        "복습", "예습", "학습", "공부", "이해",
        # 인물/사건 탐구
        "인물", "사건", "배경", "원인", "결과", "의미", "영향",
        # 비교/분석
        "비교", "분석", "차이", "공통점", "연계", "연결",
        # 능력/범위 확인
        "질문", "어떤", "무슨", "뭐", "뭘", "어디",
        # 학습 현황
        "현황", "진도", "상태", "수준", "실력", "취약", "약점",
        # 목차/커리큘럼
        "목차", "커리큘럼", "단원", "과정", "범위",
        # 채점/정답
        "정답", "채점", "맞아", "틀려", "오답",
        # 심화/기초
        "심화", "기초", "기본", "초급", "고급", "어려운", "쉬운",
    ]
    if any(kw in question_lower for kw in tutor_context_keywords):
        logger.info(f"튜터 문맥 키워드 매칭 → 통과: '{q_stripped}'")
        return True

    # ── 4순위: 짧은 문장(8자 이하) → 통과 (버튼 클릭 단답 대응) ──
    if len(q_stripped) <= 8:
        logger.info(f"짧은 문장 → 통과: '{q_stripped}'")
        return True

    # 한국사 키워드 목록 (대폭 확장)
    korean_history_keywords = [
        # 시대
        "고조선", "삼국", "고구려", "백제", "신라", "가야", "통일신라", "발해",
        "고려", "조선", "대한제국", "일제", "일제강점기", "해방", "광복",
        "삼국시대", "고려시대", "조선시대", "근현대",
        # 왕조/왕
        "세종", "태조", "태종", "세조", "성종", "연산군", "중종", "선조",
        "광해군", "인조", "효종", "현종", "숙종", "영조", "정조", "순조",
        "헌종", "철종", "고종", "순종", "왕건", "이성계", "단군",
        # 인물
        "이순신", "이황", "이이", "정약용", "김정호", "장영실", "신사임당",
        "흥선대원군", "민씨", "명성황후", "안중근", "윤봉길", "김구",
        "이봉창", "박은식", "신채호", "전봉준", "김옥균", "박영효",
        "강감찬", "을지문덕", "계백", "김유신", "원효", "의상",
        # 사건
        "임진왜란", "병자호란", "한산도대첩", "행주대첩", "살수대첩",
        "병인양요", "신미양요", "갑신정변", "동학농민운동", "갑오개혁",
        "을미사변", "아관파천", "을사조약", "한일합방", "3.1운동", "삼일운동",
        "만세운동", "봉오동전투", "청산리전투", "임오군란", "임술농민봉기",
        "홍경래의 난", "위화도회군",
        # 제도/문화
        "훈민정음", "한글", "과거제", "과거시험", "골품제", "공민왕",
        "경복궁", "창덕궁", "불국사", "석굴암", "팔만대장경",
        "쇄국", "개화", "척화비", "통리기무아문", "별기군",
        "독립협회", "독립신문", "독립운동",
        # 대외관계
        "왜", "왜구", "청", "명", "원", "몽골", "여진", "거란", "송",
        "강화도 조약", "조미수호통상조약", "열강", "제국주의", "식민지",
        # 시기/세기
        "19세기", "20세기", "구석기", "신석기", "청동기", "철기",
        "삼국통일", "후삼국",
        # 일반 역사 용어
        "역사", "한국사", "국사", "왕조", "왕", "신하", "백성", "양반",
        "노비", "농민", "수취제도", "토지제도", "군사제도"
    ]

    for keyword in korean_history_keywords:
        if keyword in question_lower:
            logger.info(f"한국사 키워드 매칭: {keyword}")
            return True

    # ── 5순위: LLM 보조 분류 (한국사 키워드 없는 긴 문장만 도달) ──
    try:
        from .kqml2nl import get_connector
        connector = get_connector()
        llm_prompt = f"""다음 메시지가 한국사 AI 튜터와의 대화에서 허용해야 하는 메시지인지 판단하세요.

허용 기준 (하나라도 해당하면 '예'):
- 한국사 관련 질문 (역사적 사건, 인물, 왕조, 문화, 제도 등)
- 학습 진행 요청 (문제 내줘, 설명해줘, 다음으로 등)
- 튜터에게 할 수 있는 자연스러운 대화 (어떤 걸 물어볼 수 있어? 등)
- 학습 상태 확인 (내 수준, 진도, 현황 등)

차단 기준 (완전히 무관한 경우만 '아니오'):
- 날씨, 요리, 스포츠, IT/프로그래밍, 연예, 게임 등 한국사와 전혀 무관한 주제

메시지: {question}

반드시 '예' 또는 '아니오' 중 하나만 답하세요."""
        response = connector.ask_with_fallback(
            prompt=llm_prompt,
            system="당신은 한국사 튜터 챗봇의 입력 필터입니다. '예' 또는 '아니오'로만 답하세요.",
            fallback_response="예"
        )
        result = "아니오" not in response.strip()  # 아니오가 없으면 통과
        logger.info(f"LLM 분류 결과: {result} - '{question}'")
        return result
    except Exception as e:
        logger.warning(f"LLM 분류 실패, 기본값 True 반환: {str(e)}")
        return True

# ==== BDI 플로우 오케스트레이터 ====
bdi_orchestrator = BDIFlowOrchestrator()

# ==== NEO Query RAG 시스템 ====
neo_rag = None
neo_kb_loader = None

def initialize_neo_rag():
    """NEO Query RAG 시스템 초기화"""
    global neo_rag, neo_kb_loader
    try:
        neo_rag = NEOQueryRAG()
        neo_kb_loader = NEOKBLoader()
        
        # .nkb 파일들 찾기 (한국사능력검정 단원 KB 우선)
        nkb_files = [
            "sample_history_units.nkb",   # 7대 단원 전체 KB (우선)
            "sample_history.nkb",
            "data/history.nkb",
            "kb_generator/sample_history.nkb"
        ]
        
        for nkb_file in nkb_files:
            if os.path.exists(nkb_file):
                logger.info(f"NEO KB 파일 발견: {nkb_file}")
                if neo_rag.load_nkb_file(nkb_file) and neo_kb_loader.load_kb_file(nkb_file):
                    logger.info("✅ NEO Query RAG 시스템 초기화 완료")
                    return True
                else:
                    logger.warning(f"NEO KB 파일 로드 실패: {nkb_file}")
        
        logger.warning("NEO KB 파일을 찾을 수 없습니다. 기본 BDI 시스템만 사용합니다.")
        return False
        
    except Exception as e:
        logger.error(f"NEO Query RAG 시스템 초기화 실패: {str(e)}")
        return False

# NEO RAG 시스템 초기화
initialize_neo_rag()

# ==== 프롬프트 기반 BDI (bdi-tutor 브랜치) — PROMPT_BDI 플래그로 활성화 ====
# 각 BDI 노드를 prompts/*.txt 로, 지식을 knowledge/unit_*.md 로 주입하는 실험 경로.
def _prompt_bdi_enabled() -> bool:
    # 프롬프트 기반 BDI 가 기본 경로. PROMPT_BDI 명시값이 우선, 없으면
    # LEGACY_BDI 가 켜지지 않은 한 ON. (레거시 NEO/RAG 경로는 예외 폴백으로 유지)
    v = os.getenv("PROMPT_BDI")
    if v is not None:
        return v.lower() in ("1", "true", "yes", "on")
    return os.getenv("LEGACY_BDI", "").lower() not in ("1", "true", "yes", "on")

_prompt_orch = None                    # PromptBDIOrchestrator (지연 초기화)
_prompt_beliefs: Dict[str, Any] = {}   # user_id -> BeliefState (세션 단위)

# 오답 에스컬레이션 시도 추적(전이 상태): (user_id, qkey) -> {"attempts":int, "recorded":bool, "ts":float}
# 예전엔 사용자당 슬롯 하나(마지막 문제)뿐이라 3문제 세트에서 Q1 오답 → Q2 오답 → Q1 오답이면 Q1 이 다시 1차
# 힌트였고 정답 공개(3차)에 닿지 못했다. 또 1·2차 오답 뒤에 포기하면 아무것도 기록되지 않았다(감사).
#   attempts — 이 문제의 오답 횟수(1=힌트, 2=유도질문, 3=설명+정답 공개). 끝나면 0 으로.
#   recorded — 숙련도(quiz_history·unit_progress)에 이미 셌는가. 문제마다 처음 채점된 한 번만 센다(맞든 틀리든).
# 크기 한도(오래된 것부터 버림)와 TTL 을 둔다. 스레드풀에서 동시에 불리므로 잠근다.
_QUIZ_ATTEMPTS_MAX = 2000
_QUIZ_ATTEMPT_TTL_S = 6 * 3600
_quiz_attempts: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_quiz_attempts_lock = threading.Lock()


def _quiz_qkey(question: str) -> str:
    """문제 글 → 안정된 키(공백 차이 무시). hash() 는 프로세스마다 달라 sha1 로."""
    norm = " ".join((question or "").split())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:20]


def _quiz_slot(user_id: str, qkey: str) -> Dict[str, Any]:
    """(user, qkey) 슬롯을 꺼내거나 만든다. _quiz_attempts_lock 을 쥔 채로 부른다."""
    now = time.time()
    key = (user_id, qkey)
    st = _quiz_attempts.get(key)
    if st is None or now - st.get("ts", 0) > _QUIZ_ATTEMPT_TTL_S:
        st = {"attempts": 0, "recorded": False, "ts": now}
        _quiz_attempts[key] = st
    st["ts"] = now
    _quiz_attempts.move_to_end(key)
    while len(_quiz_attempts) > _QUIZ_ATTEMPTS_MAX:
        _quiz_attempts.popitem(last=False)
    return st


def _claim_first_attempt(user_id: str, question: str) -> bool:
    """이 문제를 처음 채점하는가 — 그렇다면 표시하고 True(숙련도에 셀 차례)."""
    with _quiz_attempts_lock:
        st = _quiz_slot(user_id, _quiz_qkey(question))
        first = not st["recorded"]
        st["recorded"] = True
        return first


def _reset_quiz_escalation(user_id: str) -> None:
    """그 사용자의 진행 중 에스컬레이션을 모두 처음(1차 힌트)으로. 이미 센 기록(recorded)은 남긴다 — 같은 문제를
    다시 풀어도 숙련도에 두 번 들어가지 않게."""
    with _quiz_attempts_lock:
        for (uid, _q), st in _quiz_attempts.items():
            if uid == user_id:
                st["attempts"] = 0


_DESIRE_TO_INTENTION = {
    "study_unit": "qa", "take_quiz": "quiz",
    "check_progress": "guidance", "irrelevant": "incorrect",
}


def _quiz_history_text(items: List[Dict[str, Any]]) -> str:
    """퀴즈 턴을 대화 이력에 남길 글 — 문제와 보기만(정답·모범답안·해설 없이)."""
    blocks = []
    many = len(items) > 1
    for i, q in enumerate(items, 1):
        if not isinstance(q, dict) or not q.get("question"):
            continue
        lines = [(f"문제 {i}: " if many else "문제: ") + str(q["question"]).strip()]
        lines += [str(o) for o in (q.get("options") or [])]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) or "문제를 생성하지 못했습니다."


_QUIZ_ANSWER_LINE = _re.compile(r"^\s*\(?\s*(정답|모범\s*답안|해설)")


def _strip_quiz_answers(text: str) -> str:
    """구조화 데이터가 없을 때(레거시 경로) — '정답:'·'모범답안'·'해설:' 줄부터 끝까지 잘라 문제만 남긴다."""
    kept = []
    for line in (text or "").splitlines():
        if _QUIZ_ANSWER_LINE.match(line):
            break
        kept.append(line)
    return "\n".join(kept).rstrip() or "문제를 생성하지 못했습니다."


def _get_prompt_orchestrator():
    global _prompt_orch
    if _prompt_orch is None:
        from prompt_bdi import PromptBDIOrchestrator
        _prompt_orch = PromptBDIOrchestrator()
        logger.info("PromptBDIOrchestrator 초기화 완료 (PROMPT_BDI)")
    return _prompt_orch


def run_prompt_bdi_pipeline(question: str, user_id: str = "default",
                            selected_pdf_ids: Optional[List[str]] = None,
                            force_unit_id: Optional[int] = None) -> Dict[str, Any]:
    """프롬프트 기반 BDI 경로. 기존 /ask 응답 키와 호환되도록 결과를 매핑한다.
    PDF 참조 토글 ON 으로 선택 PDF가 오면 build_multi_pdf_context 로 검색해 1차 근거로 주입한다."""
    from prompt_bdi.state import BeliefState
    from prompt_bdi import belief_store
    orch = _get_prompt_orchestrator()
    is_student = "@" in user_id and user_id != "default"

    # Belief 로드: 학생이면 DB(영속)에서, 아니면 인메모리 캐시
    belief = None
    if is_student:
        try:
            conn = get_student_db_connection(user_id)
            try:
                belief = belief_store.load_belief(conn)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"Belief 로드 실패({user_id}): {e}")
    if belief is None:
        belief = _prompt_beliefs.get(user_id) or BeliefState()
    _prompt_beliefs[user_id] = belief

    # weak_units: 진단 숙련도(<50) 우선, 없으면 unit_progress 요약 폴백
    try:
        if belief.unit_mastery:
            belief.weak_units = sorted(u for u, m in belief.unit_mastery.items() if m < 50)
        else:
            summary = get_unit_progress_summary(user_id)
            belief.weak_units = [int(u) for u in summary.get("weak_units", []) if str(u).isdigit()]
    except Exception:
        pass

    # PDF 참조 토글 ON: 선택 PDF를 RAG 검색해 1차 근거로 주입
    pdf_context, pdf_citations = "", []
    if selected_pdf_ids and is_student:
        try:
            from .pdf_routes import build_multi_pdf_context
            pdf_context, pdf_citations = build_multi_pdf_context(user_id, selected_pdf_ids, question)
        except Exception as e:
            logger.warning(f"[PROMPT_BDI] PDF 참조 컨텍스트 생성 실패: {e}")

    # 단원 집중 모드(/unit/{id}): 선택 PDF가 없고 그 단원에 교재 슬라이스가 연결돼 있으면
    # 그 슬라이스를 RAG로 검색해 1차 근거로 주입(에이전트가 교재를 실제로 참고하게 한다).
    slice_unit: Optional[int] = None   # 교재 슬라이스를 근거로 쓴 단원(=이 턴은 그 단원 학습)
    if not pdf_context and force_unit_id:
        try:
            from . import textbook_book_routes as TB
            book_n = TB.book_unit_for(int(force_unit_id))
            if book_n:
                pdf_context, pdf_citations = TB.build_slice_context(book_n, question)
                if pdf_context:
                    slice_unit = int(force_unit_id)
                    logger.info(f"[PROMPT_BDI] 교재 슬라이스 주입: tutor_unit={force_unit_id} book_unit={book_n} hits={len(pdf_citations)}")
        except Exception as e:
            logger.warning(f"[PROMPT_BDI] 교재 슬라이스 컨텍스트 생성 실패: {e}")

    history = get_conversation_context(user_id)
    res = orch.process(question, history=history, belief=belief, pdf_context=(pdf_context or None), force_unit_id=force_unit_id)

    answer = res.get("final_answer", "")
    # 참고 PDF 출처 푸터 (QA 답변에만)
    if pdf_citations and answer and not res.get("quiz_data"):
        by_pdf: Dict[str, list] = {}
        for c in pdf_citations:
            by_pdf.setdefault(c["title"], []).append(c["page"])
        parts = []
        for title, pages in by_pdf.items():
            uniq = sorted({p for p in pages if p is not None})
            pg = ", ".join(f"p.{p}" for p in uniq)
            parts.append(f"{title} ({pg})" if pg else title)
        answer += "\n\n---\n*📄 참고 자료: " + " · ".join(parts) + "*"
    desire = res.get("desire")
    debug = res.get("debug") or {}
    # 진도는 **이번 턴에 라우팅된 단원**으로 — 예전엔 belief.current_unit(직전 단원)을 써서, 3단원을 공부한 뒤
    # "내 학습 현황", 무관한 질문, PDF 근거 질문을 해도 3단원 study_count·topic 이 올랐다(감사).
    # 라우팅(debug.unit_id)은 단원 학습·퀴즈 턴에만 있다. 현황·무관·오버뷰·PDF 턴은 단원을 기록하지 않는다.
    # 단원 집중 모드(/unit/{id})에서 그 단원 교재 슬라이스를 근거로 쓴 턴은 그 단원 학습이다.
    if debug.get("pdf") or debug.get("overview"):
        routed_unit = slice_unit if (debug.get("pdf") and slice_unit) else None
    else:
        routed_unit = debug.get("unit_id")
    intention = _DESIRE_TO_INTENTION.get(desire, "qa")
    unit_key = str(routed_unit) if routed_unit else None
    unit_name = UNIT_KEYWORDS.get(unit_key, {}).get("name", "") if unit_key else ""

    raw_items = [q for q in (res.get("quiz_list") or []) if isinstance(q, dict) and q.get("question")]
    if not raw_items and isinstance(res.get("quiz_data"), dict) and res["quiz_data"].get("question"):
        raw_items = [res["quiz_data"]]
    # 퀴즈 턴의 이력엔 문제·보기만 — 정답·해설까지 남기면 새로 고침한 '이전 대화'에 그대로 보여
    # "정답 즉시 비공개" 에스컬레이션이 무력화됐다(감사). 채점은 화면의 문항 데이터로 하므로 이력과 무관하다.
    history_answer = _quiz_history_text(raw_items) if (desire == "take_quiz" and raw_items) else answer
    add_to_conversation_history(user_id, question, history_answer, intention=intention, topic=unit_key)
    if unit_key and is_student:
        # 퀴즈는 '푼' 때(save_quiz_result)만 센다 — 문제를 내 달라고 한 것까지 quiz_count 로 세면 정답 없는 시도가
        # 하나 더 붙어, 한 문제만 맞혀도 50% 'fair'·취약 단원이 됐다(감사). 문제 생성은 학습으로 센다.
        save_unit_progress(user_id, unit_key, unit_name or "미분류", is_quiz=False)

    # Belief 영속(턴 후) — visit_unit 등 process 내부 변경 저장
    if is_student:
        try:
            conn = get_student_db_connection(user_id)
            try:
                belief_store.save_belief(conn, belief)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"Belief 저장 실패({user_id}): {e}")

    # 퀴즈 데이터 정규화 — 프런트 createQuizHTML 구조화 분기가 쓰도록 보강
    def _norm_quiz(q):
        q = dict(q)
        q["success"] = True
        q.setdefault("quiz_type", q.get("type", "objective"))
        if unit_key:
            q["unit_id"] = unit_key          # 이번 턴에 라우팅된 단원(모델이 적은 값보다 우선)
        elif q.get("unit_id") is not None:
            q["unit_id"] = str(q["unit_id"])  # 종합 퀴즈: 문항마다 오케스트레이터가 붙인 단원
        return q

    quiz_data = _norm_quiz(res.get("quiz_data")) if res.get("quiz_data") else None
    quiz_list = [_norm_quiz(q) for q in (res.get("quiz_list") or []) if q and q.get("question")]

    return {
        "success": True,
        "final_answer": answer,
        "intention": intention,
        "refined_input": res.get("debug", {}).get("refined", question),
        "result": {"type": "quiz" if desire == "take_quiz" else "answer",
                   "quiz_data": quiz_data, "quiz_list": quiz_list},
        "suggestions": [],
        "quiz_data": quiz_data,
        "quiz_list": quiz_list,
        "bdi_assessment": {
            "prompt_bdi": True,
            "desire": desire,
            "intention": intention,
            "detected_unit": ({"unit_id": unit_key, "unit_name": unit_name} if unit_key else None),
            "need_prev": res.get("need_prev") or res.get("debug", {}).get("need_prev"),
            "topic_matched": unit_name or None,
        },
    }


def run_bdi_pipeline(question: str, user_id: str = "default",
                     selected_pdf_ids: Optional[List[str]] = None,
                     force_unit_id: Optional[int] = None) -> Dict[str, Any]:
    """BDI 플로우차트 기반 파이프라인 실행 (NEO Query RAG 통합).

    selected_pdf_ids: 튜터 사이드바에서 체크한 PDF id 목록. 있으면 해당 PDF를
    근거로 검색해 답변 컨텍스트에 주입하고, '한국사 무관 질문 차단' 게이트를 우회한다.
    """
    try:
        logger.info(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        logger.info(f"[BDI 파이프라인 시작] user={user_id} | 입력: {question[:80]}")
        logger.info(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

        # 입력 검증
        if not question or len(question.strip()) < 2:
            logger.warning("[BDI] 입력 검증 실패: 질문 너무 짧음")
            return {"error": "질문이 너무 짧습니다. 2글자 이상 입력해주세요."}

        if len(question) > 1000:
            logger.warning("[BDI] 입력 검증 실패: 질문 너무 김")
            return {"error": "질문이 너무 깁니다. 1000글자 이하로 입력해주세요."}

        # 프롬프트 기반 BDI 경로 (실험적). 실패 시 기존 경로로 안전 폴백.
        if _prompt_bdi_enabled():
            logger.info("[BDI] PROMPT_BDI 활성 — 프롬프트 기반 오케스트레이터로 처리")
            try:
                return run_prompt_bdi_pipeline(question, user_id, selected_pdf_ids=selected_pdf_ids, force_unit_id=force_unit_id)
            except Exception as e:
                logger.error(f"[BDI] PROMPT_BDI 처리 실패, 기존 경로로 폴백: {e}", exc_info=True)

        # NEO Query RAG 시스템이 사용 가능한 경우
        neo_query_result = None
        neo_query_execution_result = None
        
        if neo_rag and neo_kb_loader:
            logger.info("[BDI STEP 1] NEO Query RAG 시스템 활성 — 지식베이스 검색 시작")
            try:
                # 1. 자연어 질문을 NEO query로 변환
                neo_query_result = neo_rag.convert_to_neo_query(question)
                logger.info(f"[BDI STEP 1] NEO Query 변환 결과: {neo_query_result}")
                
                # 2. NEO query 실행
                if neo_query_result and neo_query_result.get("success"):
                    neo_query = neo_query_result["query"]
                    logger.info(f"NEO Query 실행: {neo_query}")
                    
                    # NEO 엔진에서 query 실행
                    try:
                        # 간단한 매칭 방식으로 query 실행 (실제 NEO 엔진 대신)
                        execution_results = neo_kb_loader.get_engine().query_simple(neo_query)
                        neo_query_execution_result = {
                            "success": True,
                            "results": execution_results,
                            "query": neo_query
                        }
                        logger.info(f"NEO Query 실행 성공: {len(execution_results)}개 결과")
                    except Exception as e:
                        logger.warning(f"NEO Query 실행 실패: {str(e)}")
                        neo_query_execution_result = {
                            "success": False,
                            "error": str(e),
                            "query": neo_query
                        }
                        
            except Exception as e:
                logger.warning(f"NEO Query 변환 실패: {str(e)}")

        # 튜터가 참조할 PDF (사이드바 체크박스) — 체크된 PDF가 있으면 근거 검색 + 한국사 게이트 우회
        pdf_context = ""
        pdf_citations: List[Dict[str, Any]] = []
        has_pdf_refs = bool(selected_pdf_ids) and "@" in user_id and user_id != "default"
        if has_pdf_refs:
            logger.info(f"[BDI] 튜터 PDF 참조 활성 ({len(selected_pdf_ids)}개): {selected_pdf_ids}")
            try:
                from .pdf_routes import build_multi_pdf_context
                pdf_context, pdf_citations = build_multi_pdf_context(
                    user_id, selected_pdf_ids, question
                )
            except Exception as e:
                logger.warning(f"[BDI] PDF 참조 컨텍스트 생성 실패: {e}")
                pdf_context, pdf_citations = "", []

        # 학습 방향/시작 안내 질문은 항상 통과 (한국사 키워드 없어도 OK)
        logger.info("[BDI STEP 2] 학습 가이드 질문 여부 확인")
        if is_study_guidance_question(question):
            logger.info("[BDI STEP 2] → 학습 가이드 질문 감지 — 진도 기반 안내 응답 생성")
            progress = get_unit_progress_summary(user_id)
            level_info = assess_user_level(progress)
            guidance = generate_study_guidance_response(user_id, question)
            return {
                "success": True,
                "final_answer": guidance,
                "intention": "guidance",
                "refined_input": question,
                "suggestions": generate_suggestions("guidance", None, progress),
                "bdi_assessment": {
                    "is_study_guidance": True,
                    "detected_unit": None,
                    "unit_saved": False,
                    "weak_units": [UNIT_KEYWORDS.get(u, {}).get("name", u) for u in progress.get("weak_units", [])],
                    "next_recommended": progress.get("next_recommended"),
                    "intention": "guidance",
                    "topic_matched": "학습가이드",
                    "user_level": level_info,
                }
            }

        # 한국사 관련 질문인지 확인
        logger.info("[BDI STEP 3] 한국사 관련성 판별 중...")
        is_korean_history_question = is_korean_history_related(question)
        logger.info(f"[BDI STEP 3] 한국사 관련 여부: {is_korean_history_question}")

        if not is_korean_history_question and has_pdf_refs:
            # 참조 PDF를 명시적으로 선택한 경우 — 한국사 게이트 우회
            logger.info("[BDI STEP 3] → 한국사 무관이나 참조 PDF가 선택됨 — 게이트 우회")
        elif not is_korean_history_question:
            # 한국사와 관련이 없고, 참조 PDF도 없는 경우만 차단
            logger.info("[BDI STEP 3] → 한국사 무관 질문으로 차단")
            _inc_progress = get_unit_progress_summary(user_id)
            return {
                "success": False,
                "error": "한국사 교육 과정에 해당하지 않는 질문입니다. 한국사 관련 질문을 해주세요!",
                "final_answer": "오류가 발생했습니다.",
                "intention": "incorrect",
                "refined_input": question,
                "suggestions": generate_suggestions("incorrect", None, _inc_progress),
                "bdi_assessment": {
                    "is_study_guidance": False,
                    "detected_unit": None,
                    "unit_saved": False,
                    "weak_units": [],
                    "next_recommended": None,
                    "intention": "incorrect",
                    "topic_matched": None,
                }
            }

        # BDI 플로우 실행
        logger.info("[BDI STEP 4] BDI 오케스트레이터 실행 시작")
        result = bdi_orchestrator.process(question, user_id, pdf_context=pdf_context or None)
        logger.info(f"[BDI STEP 4] BDI 오케스트레이터 완료 | intention={result.get('intention')} | success={result.get('success')}")
        
        # NEO Query 정보 추가
        if neo_query_result and neo_query_result.get("success"):
            result["neo_query"] = neo_query_result["query"]
            result["neo_predicates"] = neo_query_result.get("predicates_used", [])
            result["neo_relevant_facts"] = neo_query_result.get("relevant_facts", [])
            logger.info(f"NEO Query 정보 추가: {result['neo_query']}")
            
            # NEO Query 실행 결과도 추가
            if neo_query_execution_result:
                result["neo_execution"] = neo_query_execution_result
                logger.info(f"NEO Query 실행 결과 추가: {neo_query_execution_result}")
                
                # NEO RAG에서 관련 정보를 찾았으면 LLM으로 자연어 답변 생성
                # (단, 참조 PDF가 선택된 경우 PDF 근거 답변을 덮어쓰지 않도록 건너뜀)
                if neo_query_execution_result.get("success") and not pdf_context:
                    try:
                        from .kqml2nl import get_connector
                        connector = get_connector()
                        
                        # neo_relevant_facts에서 실제 KB 내용 사용 (있으면 사용, 없으면 그냥 진행)
                        relevant_facts = []
                        if "neo_relevant_facts" in result:
                            for fact in result["neo_relevant_facts"]:
                                if "keep" in fact and "source=한국사 교재" in fact:
                                    relevant_facts.append(fact)
                        
                        context_info = "\n".join(relevant_facts) if relevant_facts else "관련 정보를 찾을 수 없습니다."
                        
                        system_prompt = """당신은 한국사 교육 전문가이자 대화형 튜터입니다. 
주어진 한국사 관련 정보를 바탕으로 학생이 이해하기 쉬운 자연스러운 한국어로 답변하고, 대화를 이끌어가세요.

답변 규칙:
1. 정확한 역사적 사실에 기반한 설명 (반드시 제공된 참고 자료에만 기반)
2. 교육적이고 이해하기 쉬운 언어 사용
3. 관련 배경과 맥락 설명
4. 학습에 도움이 되는 추가 정보 제공
5. 한국어로 작성
6. 가독성을 위해 섹션별로 구분하여 작성
7. 핵심 내용은 불릿 포인트로 정리
8. 적절한 길이로 간결하게 작성

중요: "왜?"에 대한 설명 강화
- 단순히 "무엇이 있었는가"만 설명하지 말고, 반드시 "왜" 그런 일이 일어났는지 설명하세요
- 원인과 구조 설명을 포함해야 합니다:
  * 왜 그 시점에 그런 일이 일어났는지 (시기적 배경)
  * 왜 그 주체가 그런 행동을 했는지 (행위자의 동기와 상황)
  * 왜 그 결과를 막지 못했는지 (구조적 한계)
  * 국제적 맥락에서 어떤 위치인지 (청·일·서구 열강 관계 속에서)
- 예시:
  * "왜 일본은 이 시점에 조선을 열려고 했는지" → 메이지 유신 후 서구 열강과의 경쟁, 자원 확보 필요성 등
  * "왜 조선은 이 조약을 막지 못했는지" → 군사력 차이, 국제적 고립, 내부 분열 등
  * "이게 청·일·서구 열강 흐름에서 어떤 위치인지" → 동아시아 질서 재편 과정에서의 위치

출력 형식:
## [주제명]
**핵심 요약**: [한 줄 요약]

### 기본 정보
- [핵심 사실 1]
- [핵심 사실 2]
- [핵심 사실 3]

### 원인과 배경
- [왜 일어났는지 - 시기적 배경]
- [왜 그 주체가 그런 행동을 했는지 - 동기와 상황]
- [국제적 맥락에서의 위치 - 청·일·서구 열강 관계]

### 주요 특징
- [특징 1]
- [특징 2]
- [특징 3]

### 역사적 의미
[간단한 의미 설명]"""

                        user_prompt = f"""다음 한국사 관련 정보를 바탕으로 교육적이고 이해하기 쉬운 답변을 작성해주세요:

참고 자료 (반드시 이 자료에만 기반하여 답변하세요):
{context_info}

질문: {question}

위 참고 자료를 바탕으로:
1. 학생이 이해하기 쉬운 자연스러운 한국어로 답변 작성
2. 반드시 "왜?"에 대한 설명을 포함하세요 (원인, 배경, 구조적 맥락)
3. 국제적 관계 속에서의 위치도 설명하세요

중요: 참고 자료에 없는 내용은 답변하지 마세요. 제안은 별도로 추가되므로 답변에는 포함하지 마세요."""
                        
                        # LLM 호출
                        llm_answer = connector.ask_with_fallback(
                            prompt=user_prompt,
                            system=system_prompt,
                            fallback_response=f"관련 정보: {context_info}"
                        )
                        
                        # 대화형 제안 추가 (일반화된 함수 사용)
                        # LLM 답변에 이미 제안이 포함되어 있는지 확인
                        has_existing_suggestion = "다음 단계 제안" in llm_answer or "💡" in llm_answer
                        
                        if not has_existing_suggestion:
                            from .bdi_flow_components import generate_conversational_suggestion
                            suggestion = generate_conversational_suggestion(
                                answer=llm_answer,
                                reference_info=context_info,
                                question=question
                            )
                            
                            # 제안이 있으면 추가
                            if suggestion and suggestion.strip():
                                llm_answer = llm_answer + "\n\n" + suggestion
                                logger.info("대화형 제안 추가 완료")
                            else:
                                logger.warning("대화형 제안 생성 실패 또는 없음")
                        else:
                            logger.info("LLM 답변에 이미 제안이 포함되어 있어 추가하지 않음")
                        
                        # BDI 결과를 LLM 답변으로 덮어쓰기
                        result["final_answer"] = llm_answer
                        result["llm_enhanced"] = True
                        logger.info(f"LLM 기반 답변 생성 완료: {llm_answer[:100]}...")
                        
                    except Exception as e:
                        logger.warning(f"LLM 답변 생성 실패: {str(e)}")
        
        # bdi_assessment 구성 (디버그 패널용)
        logger.info("[BDI STEP 5] 단원 감지 및 학습 진도 계산 중...")
        intention = result.get("intention", "unknown")
        detected_unit_id, detected_unit_name = detect_unit_from_topic(question)
        logger.info(f"[BDI STEP 5] 감지된 단원: {detected_unit_id} - {detected_unit_name or '없음'}")
        unit_saved = False
        progress_summary = get_unit_progress_summary(user_id)
        logger.info(f"[BDI STEP 5] 학습 진도: 취약단원={progress_summary.get('weak_units', [])} | 다음추천={progress_summary.get('next_recommended')}")

        # 참고 PDF 출처 푸터 부착 (QA 답변에만 — 퀴즈/지도 렌더링은 제외)
        if pdf_citations and result.get("final_answer"):
            rtype = (result.get("result") or {}).get("type")
            if intention != "quiz" and rtype not in ("quiz", "map"):
                by_pdf: Dict[str, list] = {}
                for c in pdf_citations:
                    by_pdf.setdefault(c["title"], []).append(c["page"])
                parts = []
                for title, pages in by_pdf.items():
                    uniq = sorted({p for p in pages if p is not None})
                    pg = ", ".join(f"p.{p}" for p in uniq)
                    parts.append(f"{title} ({pg})" if pg else title)
                result["final_answer"] += "\n\n---\n*📄 참고 자료: " + " · ".join(parts) + "*"
            result["pdf_citations"] = pdf_citations

        if result["success"]:
            # 대화 이력에 추가 (DB에 저장)
            topic = None
            if neo_query_result and neo_query_result.get("predicates_used"):
                topic = ", ".join(neo_query_result["predicates_used"][:3])

            # 퀴즈 턴은 이력에 문제만(정답·해설 없이) — prompt-BDI 경로와 같은 이유(감사).
            history_answer = result["final_answer"]
            if intention == "quiz":
                qd = (result.get("result") or {}).get("quiz_data")
                history_answer = (_quiz_history_text([qd]) if isinstance(qd, dict) and qd.get("question")
                                  else _strip_quiz_answers(result["final_answer"]))
            add_to_conversation_history(
                user_id,
                question,
                history_answer,
                intention=intention,
                topic=topic
            )

            # 학습 이력 저장
            if topic:
                save_learning_history(user_id, topic, question, history_answer)

            # 단원별 학습 진행 자동 추적 (로그인 사용자만)
            if "@" in user_id and user_id != "default" and detected_unit_id:
                is_quiz = (intention == "quiz")
                # 퀴즈 요청은 학습으로만 센다 — 채점(save_quiz_result)이 따로 센다(위와 같은 이유).
                save_unit_progress(user_id, detected_unit_id, detected_unit_name, is_quiz=False)
                unit_saved = True
                logger.info(f"[BDI STEP 6] DB 저장 완료: {user_id} → {detected_unit_id}단원 ({detected_unit_name}) | is_quiz={is_quiz}")
            elif "@" not in user_id:
                logger.info(f"[BDI STEP 6] 비로그인 사용자 — DB 저장 건너뜀 (user_id={user_id})")
            elif not detected_unit_id:
                logger.info("[BDI STEP 6] 단원 감지 실패 — DB 저장 건너뜀")

            logger.info(f"[BDI 파이프라인 완료] user={user_id} | intention={intention} | answer_len={len(result.get('final_answer',''))}")

        level_info = assess_user_level(progress_summary)
        result["bdi_assessment"] = {
            "is_study_guidance": False,
            "detected_unit": {"unit_id": detected_unit_id, "unit_name": detected_unit_name} if detected_unit_id else None,
            "unit_saved": unit_saved,
            "weak_units": [UNIT_KEYWORDS.get(u, {}).get("name", u) for u in progress_summary.get("weak_units", [])],
            "next_recommended": progress_summary.get("next_recommended"),
            "intention": intention,
            "topic_matched": detected_unit_name if detected_unit_id else None,
            "user_level": level_info,
        }

        # 다음 단계 클릭 제안 (수준별)
        result["suggestions"] = generate_suggestions(intention, detected_unit_id, progress_summary)

        return result
        
    except Exception as e:
        import traceback
        logger.error(f"[BDI 파이프라인 오류] {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        return {"error": f"시스템 오류가 발생했습니다: {str(e)}"}

# ==== FastAPI 엔드포인트 ====
class QueryInput(BaseModel):
    text: str
    user_id: Optional[str] = "default"  # 무시한다 — 사용자는 토큰에서만(_require_user). 옛 클라이언트 호환용 자리.
    selected_pdf_ids: Optional[List[str]] = None  # 튜터가 참조할 PDF (사이드바 체크박스)
    unit_id: Optional[int] = None  # 단원 집중 모드(/unit/{id})에서 강제 단원 컨텍스트(라우터 우회)

    @field_validator('text')
    @classmethod
    def validate_text(cls, v):
        if not v or len(v.strip()) < 2:
            raise ValueError('질문은 2글자 이상이어야 합니다.')
        if len(v) > 1000:
            raise ValueError('질문은 1000글자 이하여야 합니다.')
        return v.strip()

class QueryResponse(BaseModel):
    success: bool
    message: Optional[str] = None
    error: Optional[str] = None
    data: Optional[Dict[str, Any]] = None


class UserCreate(BaseModel):
    email: EmailStr
    password: str
    full_name: Optional[str] = None

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        if len(v) < 4:
            raise ValueError("비밀번호는 4자 이상이어야 합니다.")
        return v


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    email: EmailStr

@app.get("/")
def root():
    return {
        "message": "BDI Tutor Chat API",
        "version": "1.0.0",
        "status": "running",
        "endpoints": {
            "chat": "/chat",
            "ask": "/ask (POST)",
            "health": "/health"
        }
    }


# ==== 인증 관련 API ====
@app.post("/auth/signup", response_model=TokenResponse)
def signup(user: UserCreate):
    """학생/사용자 회원가입"""
    # 이메일은 소문자로 — users 는 대소문자를 구분하는데 NTFS 는 안 해서, A@x.com 과 a@x.com 이 DB 파일 하나를
    # 나눠 썼다(감사). 중복 검사도 대소문자 무시.
    email = accounts.normalize_email(str(user.email))
    conn = get_db_connection()
    try:
        cur = conn.execute("SELECT id FROM users WHERE lower(email) = lower(?)", (email,))
        if cur.fetchone():
            raise HTTPException(status_code=400, detail="이미 가입된 이메일입니다.")

        hashed = hash_password(user.password)
        now = datetime.now(timezone.utc).isoformat()
        try:
            cur = conn.execute(
                "INSERT INTO users (email, full_name, hashed_password, created_at) VALUES (?, ?, ?, ?)",
                (email, user.full_name, hashed, now),
            )
            # 저장소 키(파일·폴더 이름)는 같은 트랜잭션에서 — 다른 계정·교재 폴더와 겹치지 않게 정한다.
            accounts.assign_storage_key(conn, cur.lastrowid, email)
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            raise HTTPException(status_code=400, detail="이미 가입된 이메일입니다.")
    finally:
        conn.close()

    # 학생별 개인 DB 초기화
    try:
        init_student_db(email)
        logger.info(f"학생 DB 생성 완료: {email}")
    except Exception as e:
        logger.error(f"학생 DB 생성 실패 ({email}): {str(e)}")

    token = create_token(email)
    return TokenResponse(access_token=token, email=email)


@app.post("/auth/login", response_model=TokenResponse)
def login(user: UserLogin):
    """로그인"""
    conn = get_db_connection()
    try:
        # 대소문자 무시 — 같은 글자의 정확한 행이 있으면 그것, 없으면 대소문자만 다른 행(가입 때 소문자로 저장).
        cur = conn.execute(
            "SELECT email, hashed_password FROM users WHERE lower(email) = lower(?) "
            "ORDER BY (email = ?) DESC, id LIMIT 1", (str(user.email), str(user.email))
        )
        row = cur.fetchone()
    finally:
        conn.close()

    if not row or not verify_password(user.password, row["hashed_password"]):
        raise HTTPException(status_code=401, detail="이메일 또는 비밀번호가 올바르지 않습니다.")

    email = row["email"]
    
    # 학생별 개인 DB 확인 및 초기화 (없으면 생성)
    try:
        student_db_path = get_student_db_path(email)
        existed = os.path.exists(student_db_path)
        # IF NOT EXISTS DDL 이므로 항상 호출해 기존 사용자에게 누락 테이블을 보충(idempotent)
        init_student_db(email)
        if existed:
            # 기존 DB가 있으면 대화 이력 로드
            load_student_conversation_history(email)
            logger.info(f"학생 DB 확인 완료: {email}")
        else:
            logger.info(f"학생 DB 생성 완료 (로그인 시): {email}")
    except Exception as e:
        logger.error(f"학생 DB 확인/생성 실패 ({email}): {str(e)}")

    token = create_token(email)
    return TokenResponse(access_token=token, email=email)


@app.post("/auth/logout")
def logout(authorization: Optional[str] = Header(None)):
    """로그아웃 (토큰 무효화)"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=400, detail="Authorization 헤더가 필요합니다.")

    token = authorization.split(" ", 1)[1]
    if token in active_tokens:
        del active_tokens[token]
    try:
        conn = get_db_connection()
        try:
            conn.execute("DELETE FROM user_tokens WHERE token = ?", (token,))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass
    return {"success": True}

@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "active_sessions": len(user_sessions),
        "timestamp": "2024-01-01T00:00:00Z"
    }

@app.post("/ask", response_model=QueryResponse)
def ask_question(data: QueryInput, authorization: Optional[str] = Header(None)):
    """사용자 질문을 처리하고 BDI 파이프라인을 실행합니다."""
    # 사용자는 토큰에서만 — body 의 user_id 는 무시한다. try 밖에서: 401 이 아래 except 에 먹혀 200 이 되지 않게.
    user_id = _require_user(authorization)
    try:
        result = run_bdi_pipeline(data.text, user_id, selected_pdf_ids=data.selected_pdf_ids, force_unit_id=data.unit_id)
        
        if "error" in result and not result.get("success"):
            return QueryResponse(
                success=False,
                error=result["error"],
                data=result  # bdi_assessment 등 디버그 정보 포함
            )
        else:
            return QueryResponse(
                success=True,
                message="질문이 성공적으로 처리되었습니다.",
                data=result
            )
            
    except Exception as e:
        logger.error(f"API 엔드포인트 오류: {str(e)}")
        return QueryResponse(
            success=False,
            error=f"서버 내부 오류가 발생했습니다: {str(e)}"
        )

class SubjectiveGradingInput(BaseModel):
    question: str
    user_answer: str
    model_answer: str
    reference: Optional[str] = None  # 문제 생성 시 사용된 참고 자료
    user_id: Optional[str] = "default"  # 무시한다 — 채점 결과는 토큰의 사용자 DB 에만 저장
    unit_id: Optional[str] = None       # 단원 ID (자동 감지 가능)

class SubjectiveGradingResponse(BaseModel):
    success: bool
    score: Optional[float] = None  # 0.0 ~ 1.0 (0% ~ 100%)
    feedback: Optional[str] = None
    is_correct: Optional[bool] = None
    error: Optional[str] = None

@app.post("/grade/subjective", response_model=SubjectiveGradingResponse)
def grade_subjective_answer(data: SubjectiveGradingInput, authorization: Optional[str] = Header(None)):
    """주관식 답안을 LLM을 사용하여 채점합니다."""
    # 사용자는 토큰에서만(없거나 만료면 401) — body 의 user_id 로 남의 DB 에 채점 결과를 쓰던 길을 닫는다(감사).
    auth_user_id = _require_user(authorization)
    try:
        from .kqml2nl import get_connector
        connector = get_connector()
        
        system_prompt = """당신은 한국사 교육 전문가이자 채점 교사입니다. 학생의 주관식 답안을 모범답안과 비교하여 채점해주세요.

중요: 반드시 제공된 참고 자료(reference)에 기반해서만 채점해야 합니다. 참고 자료에 없는 내용은 정답으로 인정하지 않습니다.

채점 규칙:
1. 참고 자료 기반: 제공된 참고 자료에 명시된 내용만 정답으로 인정
2. 정확성: 핵심 내용이 참고 자료와 모범답안에 일치하는지 확인
3. 완전성: 중요한 포인트가 누락되지 않았는지 확인
4. 표현: 의미가 통하는지 확인 (완벽한 문장일 필요는 없음)
5. 관대한 채점: 핵심 내용이 참고 자료에 맞으면 부분 점수 부여
6. 교육적 피드백: 개선점이나 보완할 내용을 친절하게 제시

채점 기준:
- 90-100점: 참고 자료의 핵심 내용이 모두 포함되고 정확함
- 70-89점: 참고 자료의 핵심 내용 대부분 포함, 일부 누락 또는 부정확
- 50-69점: 참고 자료의 핵심 내용 일부 포함, 상당 부분 누락 또는 부정확
- 30-49점: 참고 자료의 핵심 내용 소수만 포함, 대부분 누락 또는 부정확
- 0-29점: 참고 자료의 핵심 내용이 거의 없거나 전혀 관련 없음

출력 형식 (JSON):
{
    "score": 0.0~1.0 (0.0은 0점, 1.0은 100점),
    "is_correct": true/false (70점 이상이면 true),
    "feedback": "채점 결과와 피드백을 한국어로 작성"
}"""

        # 참고 자료가 있으면 포함, 없으면 경고
        reference_section = ""
        if data.reference and data.reference.strip():
            reference_section = f"""

참고 자료 (반드시 이 자료에 기반해서만 채점하세요):
{data.reference}

중요: 위 참고 자료에 명시된 내용만 정답으로 인정하고, 참고 자료에 없는 내용은 정답으로 인정하지 마세요."""
        else:
            reference_section = "\n\n경고: 참고 자료가 제공되지 않았습니다. 모범답안을 기준으로 채점하되, 참고 자료 기반 채점이 권장됩니다."

        user_prompt = f"""다음 주관식 문제의 학생 답안을 채점해주세요.

문제: {data.question}

모범답안: {data.model_answer}

학생 답안: {data.user_answer}{reference_section}

위 정보를 바탕으로 학생 답안을 채점하고, 점수(0.0~1.0), 정답 여부(true/false), 그리고 교육적 피드백을 제공해주세요. JSON 형식으로만 답변해주세요."""

        response = connector.ask(user_prompt, system_prompt)
        
        # JSON 파싱 시도
        import json
        import re
        
        # JSON 부분만 추출
        json_match = re.search(r'\{[^{}]*\}', response, re.DOTALL)
        if json_match:
            try:
                grading_result = json.loads(json_match.group())
                score = float(grading_result.get("score", 0.0))
                is_correct = grading_result.get("is_correct", score >= 0.7)
                feedback = grading_result.get("feedback", "채점이 완료되었습니다.")
                
                # 채점 결과 DB 저장
                _save_grading_to_db(data, score, is_correct, feedback, auth_user_id)
                return SubjectiveGradingResponse(
                    success=True,
                    score=score,
                    is_correct=is_correct,
                    feedback=feedback
                )
            except (json.JSONDecodeError, ValueError, KeyError) as e:
                logger.warning(f"JSON 파싱 실패, 기본 채점 수행: {str(e)}")

        # JSON 파싱 실패 시 간단한 키워드 매칭으로 폴백
        user_answer_lower = data.user_answer.lower()
        model_answer_lower = data.model_answer.lower()

        keywords = [w for w in model_answer_lower.split() if len(w) > 2]
        matched_keywords = sum(1 for kw in keywords[:10] if kw in user_answer_lower)
        total_keywords = min(len(keywords), 10)
        score = (matched_keywords / total_keywords) if total_keywords > 0 else 0.5
        is_correct = score >= 0.7
        feedback = f"키워드 매칭 기반 채점: {int(score * 100)}점. {'정답에 가깝습니다!' if is_correct else '모범답안을 참고하여 보완해주세요.'}"

        _save_grading_to_db(data, score, is_correct, feedback, auth_user_id)
        return SubjectiveGradingResponse(
            success=True,
            score=score,
            is_correct=is_correct,
            feedback=feedback
        )

    except Exception as e:
        logger.error(f"주관식 채점 오류: {str(e)}")
        return SubjectiveGradingResponse(
            success=False,
            error=f"채점 중 오류가 발생했습니다: {str(e)}"
        )


def _save_grading_to_db(data: "SubjectiveGradingInput", score: float, is_correct: bool, feedback: str, auth_user_id: Optional[str] = None):
    """채점 결과를 DB에 저장하는 헬퍼"""
    try:
        user_id = auth_user_id or "default"   # body 의 user_id 는 믿지 않는다
        if "@" not in user_id or user_id == "default":
            return
        # 같은 문제는 처음 채점된 한 번만 센다(/api/quiz/answer 와 같은 장부) — 두 길로 두 번 세지 않게.
        if not _claim_first_attempt(user_id, data.question):
            return
        # 단원 감지
        unit_id = data.unit_id
        unit_name = None
        if not unit_id:
            unit_id, unit_name = detect_unit_from_topic(data.question)
        if unit_id and not unit_name:
            unit_name = UNIT_KEYWORDS.get(unit_id, {}).get("name", "미분류")
        save_quiz_result(
            user_id=user_id,
            unit_id=unit_id or "unknown",
            unit_name=unit_name or "미분류",
            question=data.question,
            user_answer=data.user_answer,
            correct_answer=data.model_answer,
            is_correct=is_correct,
            score=score,
            feedback=feedback
        )
    except Exception as e:
        logger.warning(f"채점 결과 DB 저장 실패: {str(e)}")


# ==== 우선순위 2: 오답 3단계 에스컬레이션 + AI 선제 발화 ====
_CIRCLED_NUM = {"①": 1, "②": 2, "③": 3, "④": 4, "⑤": 5}


def _answer_choice_num(s: Optional[str]) -> Optional[int]:
    """답안 문자열에서 보기 번호(1~5) 추출. ①~⑤ 또는 선두 숫자."""
    if not s:
        return None
    t = str(s).strip()
    for ch, n in _CIRCLED_NUM.items():
        if ch in t:
            return n
    import re as _re
    m = _re.match(r"\s*(\d)", t)
    if m and 1 <= int(m.group(1)) <= 5:
        return int(m.group(1))
    return None


class QuizAnswerInput(BaseModel):
    question: str
    user_answer: str
    model_answer: str
    q_type: str = "objective"          # objective | subjective
    unit_id: Optional[str] = None
    reference: Optional[str] = None
    user_id: Optional[str] = "default"  # 무시한다 — 사용자는 토큰에서만


@app.post("/api/quiz/answer")
def quiz_answer(data: QuizAnswerInput, authorization: Optional[str] = Header(None)):
    """퀴즈 답안 채점 + 오답 3단계 에스컬레이션.

    오답 시 정답을 즉시 공개하지 않는다: 1차 힌트 → 2차 유도질문 → 3차 직접설명.
    정답이거나 3차에 도달하면 reveal=true 로 정답을 공개한다.
    숙련도(quiz_history·unit_progress)에는 문제마다 처음 채점된 결과를 한 번만 기록한다 — 오답 뒤 포기해도 남는다.
    """
    user_id = _require_user(authorization)   # body 의 user_id 는 무시(감사)
    is_student = "@" in user_id and user_id != "default"

    question = (data.question or "").strip()
    user_ans = (data.user_answer or "").strip()
    unit_id_int = int(data.unit_id) if (data.unit_id and str(data.unit_id).isdigit()) else None

    # 채점
    score = 0.0
    feedback = ""
    if data.q_type == "subjective":
        try:
            orch = _get_prompt_orchestrator()
            g = orch.grade(question, data.model_answer, user_ans, unit_id=unit_id_int)
            score = float(g.get("score", 0) or 0)
            feedback = g.get("feedback", "") or ""
            is_correct = score >= 0.7
        except Exception as e:
            logger.error(f"주관식 채점 실패: {e}")
            score, is_correct = 0.0, False
    else:
        un, cn = _answer_choice_num(user_ans), _answer_choice_num(data.model_answer)
        is_correct = (un is not None and cn is not None and un == cn)
        score = 1.0 if is_correct else 0.0

    # 시도 상태 — (사용자, 문제)마다 따로. 다른 문제를 풀어도 이 문제의 횟수는 그대로다.
    with _quiz_attempts_lock:
        st = _quiz_slot(user_id, _quiz_qkey(question))
        first_grading = not st["recorded"]
        st["recorded"] = True
        if is_correct:
            attempt = st["attempts"]
            st["attempts"] = 0              # 끝 — 같은 문제를 다시 받으면 1차 힌트부터
        else:
            st["attempts"] += 1
            attempt = st["attempts"]
            if attempt >= 3:
                st["attempts"] = 0

    unit_name = UNIT_KEYWORDS.get(str(unit_id_int), {}).get("name", "미분류") if unit_id_int else "미분류"

    # 숙련도는 처음 채점된 한 번만(맞든 틀리든). 예전엔 정답이거나 3차에 닿았을 때만 기록해, 1·2차 오답 뒤에
    # 포기한 문제는 아무 데도 남지 않았다(감사). save_quiz_result 가 quiz_count 를 세는 유일한 곳이라 두 번 세지 않는다.
    if first_grading and is_student and unit_id_int:
        try:
            save_quiz_result(user_id, str(unit_id_int), unit_name, question,
                             user_ans, data.model_answer, is_correct, score, feedback)
        except Exception as e:
            logger.warning(f"퀴즈 결과 저장 실패: {e}")

    if is_correct:
        return {"correct": True, "stage": "correct", "reveal": True,
                "answer": data.model_answer,
                "message": feedback or "정답이야! 잘했어. 다음으로 넘어가볼까?",
                "score": score, "can_retry": False}

    # 오답 → 에스컬레이션
    orch = _get_prompt_orchestrator()
    if attempt < 3:
        stage = attempt  # 1=힌트, 2=유도질문
        msg = orch.escalate(stage, question, data.model_answer, user_ans, unit_id=unit_id_int)
        return {"correct": False, "stage": "hint" if stage == 1 else "leading",
                "reveal": False, "can_retry": True, "attempt": attempt,
                "message": msg.get("message", "조금만 더 생각해볼까?")}
    # 3차 — 직접 설명 + 정답 공개
    msg = orch.escalate(3, question, data.model_answer, user_ans, unit_id=unit_id_int)
    return {"correct": False, "stage": "explain", "reveal": True,
            "answer": data.model_answer, "can_retry": False, "attempt": attempt,
            "message": msg.get("message", f"정답은 {data.model_answer} 야.")}


@app.get("/api/proactive/opener")
def proactive_opener(authorization: Optional[str] = Header(None)):
    """세션 진입 직후 AI 선제 발화. 약점·목표 기반으로 먼저 말을 건다."""
    # 토큰이 없거나 만료면 401 — 예전엔 조용히 익명('default')으로 답해 화면이 만료를 알아채지 못했다.
    user_id = _require_user(authorization)
    from prompt_bdi.state import BeliefState
    from prompt_bdi import belief_store
    belief = None
    if "@" in user_id and user_id != "default":
        try:
            conn = get_student_db_connection(user_id)
            try:
                belief = belief_store.load_belief(conn)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"opener Belief 로드 실패: {e}")
    belief = belief or BeliefState()
    try:
        orch = _get_prompt_orchestrator()
        res = orch.proactive_opener(belief)
        return {"success": True, "message": res.get("message", ""),
                "suggested_unit": res.get("suggested_unit"),
                "diagnosed": belief.diagnosed}
    except Exception as e:
        logger.error(f"선제 발화 생성 실패: {e}")
        return {"success": False, "message": "", "suggested_unit": None,
                "diagnosed": belief.diagnosed}


# ==== 우선순위 3: 단원 네비게이션 사이드바 ====
_MASTERY_PCT = {"excellent": 90, "good": 70, "fair": 50, "weak": 30, "unknown": 0}


def _weakness_label(progress: float, has_data: bool) -> str:
    if not has_data:
        return "미측정"
    if progress < 50:
        return "약"
    if progress < 70:
        return "중"
    return "강"


@app.get("/api/units/overview")
def units_overview(authorization: Optional[str] = Header(None)):
    """단원별 진행도·숙련도·신뢰구간·취약도·마지막 학습일 + AI 추천 단원."""
    user_id = _require_user(authorization)   # 만료면 401(빈 익명 현황을 돌려주지 않는다)
    is_student = "@" in user_id and user_id != "default"

    diag: Dict[int, Dict[str, float]] = {}
    prog: Dict[int, Dict[str, Any]] = {}
    diagnosed = False
    recommended = None
    if is_student:
        try:
            conn = get_student_db_connection(user_id)
            try:
                row = conn.execute(
                    "SELECT id FROM diagnostic_sessions WHERE status='completed' ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if row:
                    diagnosed = True
                    for r in conn.execute(
                        "SELECT unit_id, mastery, ci_low, ci_high FROM diagnostic_mastery WHERE session_id=?",
                        (row["id"],),
                    ):
                        diag[int(r["unit_id"])] = {"mastery": r["mastery"], "ci_low": r["ci_low"], "ci_high": r["ci_high"]}
                for r in conn.execute(
                    "SELECT unit_id, mastery_level, last_studied FROM unit_progress"
                ):
                    if str(r["unit_id"]).isdigit():
                        prog[int(r["unit_id"])] = {"mastery_level": r["mastery_level"], "last_studied": r["last_studied"]}
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"units overview 조회 실패: {e}")
        # AI 추천 단원: 진단 약점 우선, 없으면 unit_progress 요약의 next_recommended
        weak = sorted(u for u, d in diag.items() if d["mastery"] < 50)
        if weak:
            recommended = weak[0]
        else:
            summary = get_unit_progress_summary(user_id)
            nr = summary.get("next_recommended")
            recommended = int(nr) if nr and str(nr).isdigit() else None

    units = []
    for uid in range(1, 8):
        name = UNIT_KEYWORDS.get(str(uid), {}).get("name", f"{uid}단원")
        has_ci = uid in diag
        if has_ci:
            mastery = round(diag[uid]["mastery"], 1)
            ci_low, ci_high = diag[uid]["ci_low"], diag[uid]["ci_high"]
            progress = mastery
            has_data = True
        else:
            ml = prog.get(uid, {}).get("mastery_level", "unknown")
            progress = _MASTERY_PCT.get(ml, 0)
            mastery, ci_low, ci_high = progress, None, None
            has_data = uid in prog
        last_studied = (prog.get(uid, {}).get("last_studied") or "")[:10]
        units.append({
            "unit_id": uid, "unit_name": name,
            "progress": progress, "mastery": mastery,
            "ci_low": ci_low, "ci_high": ci_high, "has_ci": has_ci,
            "weakness": _weakness_label(progress, has_data),
            "last_studied": last_studied,
            "recommended": (uid == recommended),
            "keywords": (UNIT_KEYWORDS.get(str(uid), {}).get("keywords", []) or [])[:14],
        })
    return {"success": True, "diagnosed": diagnosed,
            "recommended_unit": recommended, "units": units}


class UnitFocusInput(BaseModel):
    unit_id: int


@app.post("/api/unit/focus")
def unit_focus(data: UnitFocusInput, authorization: Optional[str] = Header(None)):
    """단원 선택 시 세션 포커스 전환(채팅 컨텍스트 유지). 진행 중 퀴즈는 강제 종료(거부권)."""
    uid = int(data.unit_id)
    if not (1 <= uid <= 7):
        raise HTTPException(status_code=400, detail="단원 번호는 1~7 이어야 합니다.")
    # 익명('default')이면 모든 비로그인 요청이 Belief 하나를 나눠 썼다 — 토큰 필수.
    user_id = _require_user(authorization)
    is_student = "@" in user_id and user_id != "default"

    from prompt_bdi.state import BeliefState
    from prompt_bdi import belief_store
    belief = None
    if is_student:
        try:
            conn = get_student_db_connection(user_id)
            try:
                belief = belief_store.load_belief(conn)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"focus Belief 로드 실패: {e}")
    belief = belief or _prompt_beliefs.get(user_id) or BeliefState()

    # 거부권/스킵: 진행 중이던 오답 에스컬레이션 강제 종료(이미 센 숙련도 기록은 남긴다)
    _reset_quiz_escalation(user_id)
    belief.visit_unit(uid)  # current_unit + units_visited 갱신
    _prompt_beliefs[user_id] = belief
    if is_student:
        try:
            conn = get_student_db_connection(user_id)
            try:
                belief_store.save_belief(conn, belief)
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"focus Belief 저장 실패: {e}")

    name = UNIT_KEYWORDS.get(str(uid), {}).get("name", f"{uid}단원")
    try:
        orch = _get_prompt_orchestrator()
        res = orch.unit_focus_message(belief, uid)
        message = res.get("message", "")
    except Exception as e:
        logger.error(f"단원 포커스 메시지 생성 실패: {e}")
        message = f"{uid}단원 {name} 시작하자. 핵심부터 짚고 퀴즈로 점검할게."
    return {"success": True, "unit_id": uid, "unit_name": name, "message": message}


# ==== 학습 도구 — 개념 카드 / 마인드맵 (단원 지식 기반 생성) ====
@app.post("/api/unit/{uid}/cards")
def unit_concept_cards(uid: int, authorization: Optional[str] = Header(None)):
    """단원 핵심 개념을 플래시카드(front/back)로 생성."""
    if not (1 <= uid <= 7):
        raise HTTPException(status_code=400, detail="단원 번호는 1~7 이어야 합니다.")
    _require_user(authorization)   # 토큰 없이도 LLM 생성을 부를 수 있었다 — 이제 401
    try:
        res = _get_prompt_orchestrator().concept_cards(uid)
    except Exception as e:
        logger.error(f"개념 카드 생성 실패(uid={uid}): {e}")
        raise HTTPException(status_code=502, detail="개념 카드를 생성하지 못했습니다. 잠시 후 다시 시도하세요.")
    if not res.get("cards"):
        raise HTTPException(status_code=502, detail="개념 카드를 만들지 못했습니다. 잠시 후 다시 시도하세요.")
    return {"success": True, **res}


@app.post("/api/unit/{uid}/mindmap")
def unit_mindmap(uid: int, authorization: Optional[str] = Header(None)):
    """단원 구조를 마인드맵(root + branches)으로 생성."""
    if not (1 <= uid <= 7):
        raise HTTPException(status_code=400, detail="단원 번호는 1~7 이어야 합니다.")
    _require_user(authorization)   # 토큰 없이도 LLM 생성을 부를 수 있었다 — 이제 401
    try:
        res = _get_prompt_orchestrator().mindmap(uid)
    except Exception as e:
        logger.error(f"마인드맵 생성 실패(uid={uid}): {e}")
        raise HTTPException(status_code=502, detail="마인드맵을 생성하지 못했습니다. 잠시 후 다시 시도하세요.")
    if not res.get("branches"):
        raise HTTPException(status_code=502, detail="마인드맵을 만들지 못했습니다. 잠시 후 다시 시도하세요.")
    return {"success": True, **res}


# ==== 필기 모드 — 에이전트/단원별 메모 (서버 저장) ====
class NoteInput(BaseModel):
    content: str = ""


def _note_key_ok(key: str) -> bool:
    return key == "overview" or (key.isdigit() and 1 <= int(key) <= 7)


@app.get("/api/notes/{key}")
def get_note(key: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    email = get_email_from_token(authorization.split(" ", 1)[1])
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    if not _note_key_ok(key):
        raise HTTPException(status_code=400, detail="잘못된 노트 키입니다.")
    content = ""
    try:
        conn = get_student_db_connection(email)
        try:
            row = conn.execute("SELECT content FROM notes WHERE agent_key=?", (key,)).fetchone()
            if row:
                content = row["content"] or ""
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"노트 로드 실패({email}/{key}): {e}")
    return {"key": key, "content": content}


@app.post("/api/notes/{key}")
def save_note(key: str, data: NoteInput, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    email = get_email_from_token(authorization.split(" ", 1)[1])
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    if not _note_key_ok(key):
        raise HTTPException(status_code=400, detail="잘못된 노트 키입니다.")
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn = get_student_db_connection(email)
        try:
            conn.execute(
                "INSERT INTO notes (agent_key, content, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(agent_key) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at",
                (key, data.content or "", now),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"노트 저장 실패({email}/{key}): {e}")
        return {"ok": False}
    return {"ok": True, "updated_at": now}


# ==== 단원 집중 모드 페이지 (/unit/{id}) ====
_UNIT_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="ko"><head>
<meta charset="utf-8"/>
<script src="/static/marked.min.js"></script><script src="/static/purify.min.js"></script>
<title>단원 집중 모드 · BDI Tutor</title>
<style>
/*__TOPBAR_CSS__*/
*{box-sizing:border-box;} body{margin:0;font-family:'Segoe UI','Malgun Gothic',sans-serif;background:#eef1f5;color:#1f2937;}
.u-wrap{height:calc(100vh - 56px);display:flex;flex-direction:column;}
.u-subbar{display:flex;align-items:center;gap:12px;padding:10px 18px;background:#fff;border-bottom:1px solid #e8ecf3;flex-shrink:0;}
.u-back{background:#f1f5f9;border:1px solid #e8ecf3;border-radius:9px;padding:7px 12px;cursor:pointer;font-size:13px;color:#475569;}
.u-title{font-weight:800;font-size:15px;}
.u-badge{background:#eef1ff;color:#4f46e5;border:1px solid #c7d2fe;border-radius:9px;padding:5px 10px;font-size:12px;font-weight:700;}
.u-agent{margin-left:8px;color:#64748b;font-size:12.5px;} .u-agent b{color:#1f2937;}
.u-sw{margin-left:auto;background:#f5f6ff;border:1px solid #e0e7ff;color:#4f46e5;border-radius:9px;padding:7px 12px;cursor:pointer;font-size:12.5px;font-weight:600;}
.u-cols{flex:1;display:flex;min-height:0;}
.u-left{width:40%;min-width:300px;border-right:1px solid #e8ecf3;background:#fff;display:flex;flex-direction:column;min-height:0;}
.u-left-bar{display:flex;align-items:center;gap:8px;padding:9px 12px;border-bottom:1px solid #eef1f5;flex-shrink:0;}
.u-left-bar label{font-size:11.5px;color:#64748b;white-space:nowrap;}
.u-left-bar select{flex:1;min-width:0;border:1px solid #cbd5e1;border-radius:8px;padding:6px 8px;font-size:12.5px;background:#fff;color:#334155;}
.u-pdfwrap{flex:1;min-height:0;position:relative;background:#525659;}
.u-pdfwrap iframe{width:100%;height:100%;border:0;display:none;}
.u-left-empty{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:24px;text-align:center;color:#cbd5e1;}
.u-left-empty .ic{font-size:40px;} .u-left-empty .t{margin-top:10px;font-size:13px;line-height:1.6;}
.u-left-empty a{margin-top:14px;background:#667eea;color:#fff;border-radius:10px;padding:9px 16px;text-decoration:none;font-size:13px;}
.u-left .ic{font-size:40px;} .u-left .t{margin-top:10px;font-size:13px;line-height:1.6;}
.u-left a{margin-top:14px;background:#667eea;color:#fff;border-radius:10px;padding:9px 16px;text-decoration:none;font-size:13px;}
.u-center{flex:1;display:flex;flex-direction:column;min-width:0;background:#fff;}
.u-greet{display:flex;gap:12px;align-items:center;background:#f7f8ff;border:1px solid #e8ecf3;border-radius:14px;padding:14px 16px;margin:14px 18px 0;flex-shrink:0;}
.u-greet .av{width:40px;height:40px;border-radius:50%;background:#e0e7ff;display:flex;align-items:center;justify-content:center;font-size:20px;}
.u-greet b{font-size:14px;} .u-greet div small{color:#64748b;font-size:12.5px;display:block;margin-top:3px;}
.u-qa{display:flex;gap:8px;flex-wrap:wrap;padding:12px 18px 0;flex-shrink:0;}
.u-qa button{background:#fff;border:1px solid #e8ecf3;border-radius:10px;padding:8px 12px;font-size:12.5px;color:#475569;cursor:pointer;}
.u-qa button:hover{border-color:#c7d2fe;background:#fafbff;}
.u-chat{flex:1;overflow-y:auto;padding:14px 18px;min-height:0;}
.u-msg{margin:8px 0;padding:11px 14px;border-radius:14px;max-width:80%;width:fit-content;line-height:1.55;font-size:14px;}
.u-msg.bot{background:#f1f5f9;border:1px solid #e5e7eb;border-left:2px solid #667eea;color:#1f2937;margin-right:auto;}
.u-msg.user{background:#667eea;color:#fff;margin-left:auto;}
.u-input{display:flex;gap:10px;padding:14px 18px;border-top:1px solid #eef0f4;flex-shrink:0;}
.u-input input{flex:1;border:1px solid #cbd5e1;border-radius:22px;padding:11px 16px;font-size:14px;outline:none;}
.u-input button{background:#667eea;color:#fff;border:none;border-radius:22px;padding:11px 22px;cursor:pointer;font-weight:700;}
.uq{border:1px solid #e5e7eb;border-radius:12px;padding:14px;margin:8px 0;background:#fff;}
.uq .qt{font-weight:700;color:#334155;margin-bottom:6px;}
.uq .qq{color:#1f2937;margin-bottom:10px;}
.uq-opts{display:flex;flex-wrap:wrap;gap:8px;}
.uq-opt{flex:1 1 0;min-width:120px;border:1px solid #cbd5e1;border-radius:9px;padding:9px 11px;cursor:pointer;font-size:13px;background:#f8fafc;}
.uq-opt:hover{background:#eef1f8;border-color:#c7d2fe;}
.uq-opt.sel{background:#4f46e5;color:#fff;border-color:#4f46e5;font-weight:700;}
.uq-opt.ok{background:#e7f0ea;border-color:#a9cdb8;} .uq-opt.no{background:#f5e6e6;border-color:#e0b4b4;}
.uq-fb{margin-top:10px;font-size:13px;color:#334155;background:#f8fafc;border:1px solid #e5e7eb;border-radius:9px;padding:10px;display:none;}
.uq-sub{width:100%;border:1px solid #cbd5e1;border-radius:9px;padding:10px;font-size:13px;min-height:70px;}
.uq-submit{margin-top:8px;background:#667eea;color:#fff;border:none;border-radius:9px;padding:8px 16px;cursor:pointer;}
.u-right{width:330px;border-left:1px solid #e8ecf3;background:#fff;display:flex;flex-direction:column;overflow-y:auto;padding:16px;gap:18px;}
.u-sec h4{margin:0 0 10px;font-size:13.5px;color:#1f2937;}
.u-ring-row{display:flex;align-items:center;gap:14px;}
.u-ring{width:84px;height:84px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:conic-gradient(#6366f1 0%,#e8ecf3 0);}
.u-ring .in{width:62px;height:62px;border-radius:50%;background:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;}
.u-ring .in b{font-size:16px;color:#4f46e5;} .u-ring .in small{font-size:9px;color:#94a3b8;}
.u-leg{font-size:12px;color:#475569;display:flex;flex-direction:column;gap:6px;flex:1;}
.u-leg div{display:flex;align-items:center;gap:6px;} .u-leg b{margin-left:auto;color:#1f2937;}
.u-leg i{width:8px;height:8px;border-radius:50%;display:inline-block;}
.u-tools{display:grid;grid-template-columns:1fr 1fr;gap:9px;}
.u-tool{display:flex;flex-direction:column;align-items:center;gap:5px;border:1px solid #e8ecf3;border-radius:11px;padding:12px 8px;cursor:pointer;font-size:12px;color:#475569;background:#fff;}
.u-tool:hover{border-color:#c7d2fe;background:#fafbff;} .u-tool span{font-size:12px;}
.u-tags{display:flex;flex-wrap:wrap;gap:6px;}
.u-tag{background:#f1f5f9;color:#475569;border-radius:8px;padding:3px 9px;font-size:11.5px;}
#u-note{width:100%;border:1px solid #cbd5e1;border-radius:10px;padding:10px;font-size:13px;min-height:90px;resize:vertical;outline:none;}
.u-rec a{display:flex;justify-content:space-between;border:1px solid #e8ecf3;border-radius:10px;padding:11px 12px;text-decoration:none;color:#1f2937;font-size:13px;margin-bottom:8px;cursor:pointer;}
.u-rec a:hover{background:#fafbff;border-color:#c7d2fe;}
/* 학습 도구 모달 — 개념 카드 / 마인드맵 */
.u-modal{position:fixed;inset:0;background:rgba(15,23,42,.5);z-index:300;display:none;align-items:center;justify-content:center;padding:24px;}
.u-modal.show{display:flex;}
.u-modal-box{background:#fff;border-radius:16px;width:780px;max-width:94vw;max-height:88vh;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 16px 50px rgba(0,0,0,.3);}
.u-modal-head{display:flex;align-items:center;justify-content:space-between;padding:14px 18px;border-bottom:1px solid #eef1f5;font-weight:800;font-size:15px;}
.u-modal-head button{border:none;background:transparent;font-size:18px;cursor:pointer;color:#94a3b8;}
.u-modal-body{padding:16px 18px;overflow:auto;}
.u-modal-loading{padding:46px 10px;text-align:center;color:#94a3b8;font-size:13.5px;}
.u-hint{font-size:12px;color:#64748b;margin-bottom:14px;display:flex;align-items:center;gap:6px;}
.u-hint::before{content:'💡';font-size:14px;}
.u-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:16px;padding:2px;}
.u-card{perspective:1200px;height:152px;cursor:pointer;transition:transform .22s ease-out;}
.u-card:hover{transform:translateY(-3px);}
.u-card-inner{position:relative;width:100%;height:100%;transition:transform .7s cubic-bezier(.25,.85,.35,1);transform-style:preserve-3d;}
.u-card.flip .u-card-inner{transform:rotateY(180deg);}
.u-face{position:absolute;inset:0;backface-visibility:hidden;-webkit-backface-visibility:hidden;border-radius:14px;display:flex;flex-direction:column;text-align:center;overflow:hidden;box-shadow:0 6px 18px rgba(79,70,229,.13),0 2px 5px rgba(0,0,0,.04);}
.u-face.front{background:linear-gradient(135deg,#6366f1 0%,#8b5cf6 55%,#a855f7 100%);color:#fff;align-items:center;justify-content:center;padding:18px 14px;position:relative;}
.u-face.front::before{content:'';position:absolute;inset:0;background:radial-gradient(circle at 16% 12%,rgba(255,255,255,.28) 0%,transparent 42%),radial-gradient(circle at 86% 92%,rgba(0,0,0,.10) 0%,transparent 38%);pointer-events:none;}
.u-card-no{position:absolute;top:10px;left:13px;font-size:10.5px;font-weight:800;color:rgba(255,255,255,.75);letter-spacing:1.2px;font-variant-numeric:tabular-nums;}
.u-card-flip-hint{position:absolute;bottom:9px;right:12px;font-size:10px;color:rgba(255,255,255,.6);letter-spacing:.5px;}
.u-card-front-text{font-weight:800;font-size:17px;letter-spacing:.4px;line-height:1.3;text-shadow:0 1px 3px rgba(0,0,0,.18);position:relative;z-index:1;word-break:keep-all;}
.u-face.back{background:linear-gradient(180deg,#fdfcf7 0%,#f6f2e8 100%);transform:rotateY(180deg);border:1px solid #ece4d2;color:#3f3a2e;align-items:stretch;justify-content:flex-start;padding:13px 15px 14px;text-align:left;line-height:1.62;font-size:13px;overflow:auto;}
.u-card-back-title{font-size:10px;font-weight:800;color:#a16207;letter-spacing:1.6px;text-transform:uppercase;margin-bottom:7px;padding-bottom:5px;border-bottom:1px solid rgba(161,98,7,.18);flex-shrink:0;}
.u-card-back-text{flex:1;}
/* 마인드맵 — 곡선으로 가지가 뻗는 트리형 */
.mm-canvas{position:relative;padding:10px 6px;min-width:max-content;}
.mm-lines{position:absolute;top:0;left:0;pointer-events:none;z-index:0;overflow:visible;}
.mm-flow{position:relative;z-index:1;display:flex;align-items:center;gap:60px;}
.mm-root{background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff;border-radius:14px;padding:15px 20px;font-weight:800;font-size:16px;flex-shrink:0;box-shadow:0 8px 20px rgba(99,102,241,.35);text-align:center;max-width:170px;white-space:normal;line-height:1.3;}
.mm-cols{display:flex;flex-direction:column;gap:18px;}
.mm-row{display:flex;align-items:center;gap:52px;}
.mm-branch{border-radius:11px;padding:10px 15px;font-weight:700;font-size:14px;white-space:nowrap;flex-shrink:0;border:2px solid;box-shadow:0 3px 9px rgba(0,0,0,.07);transition:transform .15s;}
.mm-branch:hover{transform:translateY(-1px);}
.mm-kids{display:flex;flex-direction:column;gap:8px;}
.mm-child{background:#fff;color:#334155;border-radius:9px;padding:7px 12px;font-size:12.5px;white-space:nowrap;flex-shrink:0;border:1px solid #e3e8ef;box-shadow:0 1px 3px rgba(0,0,0,.05);transition:transform .15s,box-shadow .15s;}
.mm-child:hover{transform:translateY(-1px);box-shadow:0 3px 8px rgba(0,0,0,.1);}
</style></head>
<body>
<!--__TOPBAR_HTML__-->
<div class="u-wrap">
  <div class="u-subbar">
    <button class="u-back" onclick="location.href='/chat'">← 단원 목록으로</button>
    <span class="u-title">__UNIT_ID__. __UNIT_NAME__</span>
    <span class="u-badge">🎯 집중 모드</span>
    <span class="u-agent">현재 Agent <b>__UNIT_NAME__ Agent</b></span>
    <button class="u-sw" onclick="location.href='/chat'">↗ Overview Agent로 전환</button>
  </div>
  <div class="u-cols">
    <div class="u-left">
      <div class="u-left-bar"><label>교재 단원</label>
        <select id="u-booksel"><option value="">— 연결 안 됨 —</option></select></div>
      <div class="u-pdfwrap">
        <iframe id="u-pdf" title="단원 교재 PDF"></iframe>
        <div class="u-left-empty" id="u-pdf-empty">
          <div class="ic">📄</div>
          <div class="t">이 단원에 연결된 교재가 없습니다.<br>교재 분할에서 PDF를 나눈 뒤 위에서 단원을 선택하세요.</div>
          <a href="/textbook-split">교재 분할로 이동 →</a>
        </div>
      </div>
    </div>
    <div class="u-center">
      <div class="u-greet"><div class="av">👋</div><div><b>안녕하세요! 저는 __UNIT_NAME__ Agent입니다.</b><small>이 단원에 집중해 설명과 문제로 도와드릴게요.</small></div></div>
      <div class="u-qa">
        <button onclick="uSend('이 단원 핵심 개념 설명해줘')">📘 핵심 개념 설명</button>
        <button onclick="uSend('중요 내용 정리해줘')">🗂 중요 내용 정리</button>
        <button onclick="uSend('문제 내줘')">❓ 문제 내줘</button>
        <button onclick="uSend('용어 설명해줘')">💡 용어 설명</button>
      </div>
      <div class="u-chat" id="u-chat"></div>
      <div class="u-input"><input id="u-in" placeholder="이 단원에 대해 질문하세요..."/><button onclick="uSendInput()">전송</button></div>
    </div>
    <div class="u-right">
      <div class="u-sec"><h4>학습 진행 현황</h4>
        <div class="u-ring-row"><div class="u-ring" id="u-ring"><div class="in"><b id="u-pct">--%</b><small>이 단원</small></div></div>
        <div class="u-leg">
          <div><i style="background:#22c55e"></i> 숙련도 <b id="u-mastery">-</b></div>
          <div><i style="background:#6366f1"></i> 상태 <b id="u-state">-</b></div>
          <div><i style="background:#cbd5e1"></i> 최근 <b id="u-last">-</b></div>
        </div></div></div>
      <div class="u-sec"><h4>학습 도구</h4>
        <div class="u-tools">
          <div class="u-tool" onclick="uSend('이 단원 핵심 요약 노트 만들어줘')">📝<span>요약 노트</span></div>
          <div class="u-tool" onclick="openCards()">🃏<span>개념 카드</span></div>
          <div class="u-tool" onclick="openMindmap()">🕸<span>마인드맵</span></div>
          <div class="u-tool" onclick="uSend('퀴즈 내줘')">❓<span>퀴즈 모드</span></div>
        </div></div>
      <div class="u-sec"><h4>단원 핵심 개념</h4><div class="u-tags" id="u-tags"><span class="u-tag">불러오는 중…</span></div></div>
      <div class="u-sec"><h4>단원 메모</h4><textarea id="u-note" placeholder="이 단원 메모를 적어보세요. 자동 저장됩니다."></textarea><div style="font-size:11px;color:#94a3b8;margin-top:5px" id="u-note-st"></div></div>
      <div class="u-sec u-rec"><h4>추천 활동</h4>
        <a onclick="uSend('이 단원 개념을 요약해줘')">📑 이 단원 개념 요약 <span>›</span></a>
        <a href="/diagnostic">🧪 진단 / 실력 테스트 <span>›</span></a>
      </div>
    </div>
  </div>
</div>
<div class="u-modal" id="u-modal">
  <div class="u-modal-box">
    <div class="u-modal-head"><span id="u-modal-title">학습 도구</span><button id="u-modal-x">✕</button></div>
    <div class="u-modal-body" id="u-modal-body"></div>
  </div>
</div>
<script>
/*__TOPBAR_SCRIPT__*/
var UID = "__UNIT_ID__";
var TOKEN = localStorage.getItem('bdi_access_token') || '';
if (!TOKEN) location.href = '/chat';
function H(extra){ return Object.assign({'Authorization':'Bearer '+TOKEN,'Content-Type':'application/json'}, extra||{}); }
// 로그인 만료(401) → 토큰을 지우고 로그인 화면(/chat)으로, 이유를 붙여서. 서버는 이제 사용자를 토큰에서만 가린다
// (예전엔 만료돼도 body 의 이메일을 믿어 계속 썼다 — 감사). 401 을 '(응답이 없습니다.)'로 삼키지 않는다.
var U_EXPIRED = false;
function uExpired(){
  if (U_EXPIRED) return; U_EXPIRED = true;
  try { localStorage.removeItem('bdi_access_token'); localStorage.removeItem('bdi_user_email'); } catch(e) {}
  location.replace('/chat?expired=1');
}
function uJson(r){ if (r.status===401){ uExpired(); throw new Error('401'); } return r.json(); }
function esc(s){ return (s==null?'':String(s)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function addMsg(text, who){
  var box=document.getElementById('u-chat'); var d=document.createElement('div'); d.className='u-msg '+who;
  if (who==='bot' && window.marked){ var h=marked.parse(text); d.innerHTML=window.DOMPurify?DOMPurify.sanitize(h):h; }
  else d.textContent=text;
  box.appendChild(d); box.scrollTop=box.scrollHeight; return d;
}
// ── 학습 도구: 개념 카드 / 마인드맵 ──
function uModal(show){ document.getElementById('u-modal').classList.toggle('show', !!show); }
function uModalLoad(title){ document.getElementById('u-modal-title').textContent=title;
  document.getElementById('u-modal-body').innerHTML='<div class="u-modal-loading">생성 중… 잠시만 기다려 주세요</div>'; uModal(true); }
function uModalErr(msg){ document.getElementById('u-modal-body').innerHTML='<div class="u-modal-loading">'+esc(msg)+'</div>'; }
async function uToolFetch(path){
  var r=await fetch(path,{method:'POST',headers:H()});
  if(r.status===401){ uExpired(); throw new Error('로그인이 만료되었습니다.'); }
  if(!r.ok){ var e=await r.json().catch(function(){return {};}); throw new Error(e.detail||('오류 '+r.status)); }
  return r.json();
}
async function openCards(){
  uModalLoad('🃏 개념 카드 · __UNIT_NAME__');
  try{ var d=await uToolFetch('/api/unit/'+UID+'/cards'); renderCards(d.cards||[]); }
  catch(e){ uModalErr('개념 카드 생성 실패: '+e.message); }
}
function renderCards(cards){
  if(!cards.length){ uModalErr('카드를 만들지 못했습니다.'); return; }
  var html='<div class="u-hint">카드를 클릭하면 뒤집혀요 — 앞면은 용어, 뒷면은 설명입니다.</div>'+
    '<div class="u-cards">'+
    cards.map(function(c,i){
      var no=(i+1<10?'0':'')+(i+1);
      return '<div class="u-card"><div class="u-card-inner">'+
        '<div class="u-face front">'+
          '<span class="u-card-no">'+no+'</span>'+
          '<span class="u-card-front-text">'+esc(c.front)+'</span>'+
          '<span class="u-card-flip-hint">TAP ↻</span>'+
        '</div>'+
        '<div class="u-face back">'+
          '<div class="u-card-back-title">설명</div>'+
          '<div class="u-card-back-text">'+esc(c.back||'')+'</div>'+
        '</div></div></div>';
    }).join('')+'</div>';
  document.getElementById('u-modal-body').innerHTML=html;
}
async function openMindmap(){
  uModalLoad('🕸 마인드맵 · __UNIT_NAME__');
  try{ var d=await uToolFetch('/api/unit/'+UID+'/mindmap'); renderMindmap(d); }
  catch(e){ uModalErr('마인드맵 생성 실패: '+e.message); }
}
var MM_COLORS=['#6366f1','#0ea5e9','#10b981','#f59e0b','#ef4444','#8b5cf6','#ec4899','#14b8a6'];
function renderMindmap(d){
  var br=(d.branches||[]);
  if(!br.length){ uModalErr('마인드맵을 만들지 못했습니다.'); return; }
  var root=esc(d.root||'__UNIT_NAME__');
  var rows=br.map(function(b,i){
    var col=MM_COLORS[i%MM_COLORS.length];
    var kids=(b.children||[]).map(function(c){
      return '<div class="mm-child" style="border-left:3px solid '+col+'66">'+esc(c)+'</div>'; }).join('');
    return '<div class="mm-row" data-col="'+col+'">'+
      '<div class="mm-branch" style="background:'+col+'14;color:'+col+';border-color:'+col+'">'+esc(b.label)+'</div>'+
      (kids?'<div class="mm-kids">'+kids+'</div>':'')+'</div>';
  }).join('');
  document.getElementById('u-modal-body').innerHTML=
    '<div class="u-hint">중심 주제에서 가지가 뻗어 나가는 구조예요.</div>'+
    '<div class="mm-canvas"><svg class="mm-lines"></svg>'+
    '<div class="mm-flow"><div class="mm-root" data-root="1">'+root+'</div>'+
    '<div class="mm-cols">'+rows+'</div></div></div>';
  requestAnimationFrame(drawMindmapLines);
}
function mmCurve(x1,y1,x2,y2,col,w,op){
  var dx=Math.max(22,(x2-x1)*0.5);
  return '<path d="M'+x1+' '+y1+' C'+(x1+dx)+' '+y1+','+(x2-dx)+' '+y2+','+x2+' '+y2+
    '" fill="none" stroke="'+col+'" stroke-width="'+w+'" stroke-opacity="'+(op||1)+
    '" stroke-linecap="round"/>';
}
function drawMindmapLines(){
  var canvas=document.querySelector('.mm-canvas'); if(!canvas) return;
  var svg=canvas.querySelector('.mm-lines');
  var cb=canvas.getBoundingClientRect();
  var w=canvas.scrollWidth, h=canvas.scrollHeight;
  svg.setAttribute('width',w); svg.setAttribute('height',h);
  svg.setAttribute('viewBox','0 0 '+w+' '+h);
  var rootEl=canvas.querySelector('[data-root]'); if(!rootEl) return;
  var rr=rootEl.getBoundingClientRect();
  var rx=rr.right-cb.left, ry=rr.top-cb.top+rr.height/2;
  var paths='';
  canvas.querySelectorAll('.mm-row').forEach(function(row){
    var col=row.getAttribute('data-col');
    var lab=row.querySelector('.mm-branch'); var lr=lab.getBoundingClientRect();
    var lx=lr.left-cb.left, lcy=lr.top-cb.top+lr.height/2, brx=lr.right-cb.left;
    paths+=mmCurve(rx,ry,lx,lcy,col,3,1);
    row.querySelectorAll('.mm-child').forEach(function(ch){
      var chr=ch.getBoundingClientRect();
      var cx=chr.left-cb.left, cy=chr.top-cb.top+chr.height/2;
      paths+=mmCurve(brx,lcy,cx,cy,col,2,.45);
    });
  });
  svg.innerHTML=paths;
}
function addQuiz(list){ var box=document.getElementById('u-chat'); (list||[]).forEach(function(q,i){ if(q&&q.question) box.appendChild(buildQuiz(q,i+1)); }); box.scrollTop=box.scrollHeight; }
function buildQuiz(q, idx){
  var wrap=document.createElement('div'); wrap.className='uq'; wrap.__q=q;
  var sub=(q.quiz_type||q.type)==='subjective';
  var html='<div class="qt">문제 '+idx+(sub?' (주관식)':'')+'</div><div class="qq">'+esc(q.question||'')+'</div>';
  if (sub){ html+='<textarea class="uq-sub" placeholder="답을 작성하세요"></textarea><br><button class="uq-submit">답안 제출</button>'; }
  else { html+='<div class="uq-opts">'+(q.options||[]).map(function(o){ return '<button class="uq-opt">'+esc(o)+'</button>'; }).join('')+'</div>'; }
  html+='<div class="uq-fb"></div>'; wrap.innerHTML=html;
  if (sub){ wrap.querySelector('.uq-submit').onclick=function(){ var t=wrap.querySelector('.uq-sub').value.trim(); if(t) gradeQuiz(wrap,t,'subjective',null); }; }
  else { wrap.querySelectorAll('.uq-opt').forEach(function(b){ b.onclick=function(){ if(wrap.getAttribute('data-lock')==='1')return; wrap.querySelectorAll('.uq-opt').forEach(function(x){x.classList.remove('sel');}); b.classList.add('sel'); gradeQuiz(wrap,b.textContent,'objective',b); }; }); }
  return wrap;
}
function gradeQuiz(wrap, ans, type, btn){
  var q=wrap.__q, fb=wrap.querySelector('.uq-fb');
  fetch('/api/quiz/answer',{method:'POST',headers:H(),body:JSON.stringify({question:q.question,user_answer:ans,model_answer:q.answer||'',q_type:type,unit_id:(q.unit_id||UID)})})
   .then(uJson).then(function(d){
     fb.style.display='block'; fb.textContent=d.message||'';
     if (d.correct){ if(btn) btn.classList.add('ok'); wrap.setAttribute('data-lock','1'); }
     else if (d.can_retry){ if(btn){ btn.classList.add('no'); setTimeout(function(){ wrap.querySelectorAll('.uq-opt').forEach(function(x){x.classList.remove('no','sel');}); },1200); } }
     else { if(btn) btn.classList.add('no'); wrap.setAttribute('data-lock','1'); }
   }).catch(function(e){ if (U_EXPIRED) return; fb.style.display='block'; fb.textContent='채점 오류'; });
}
function uSendInput(){ var i=document.getElementById('u-in'); var t=i.value.trim(); if(!t)return; i.value=''; uSend(t); }
function uSend(text){
  addMsg(text,'user');
  // 사용자는 서버가 토큰에서만 가린다 — body 에 이메일을 싣지 않는다.
  fetch('/ask',{method:'POST',headers:H(),body:JSON.stringify({text:text,selected_pdf_ids:[],unit_id:parseInt(UID,10)})})
   .then(uJson).then(function(res){
     var d=res.data||{}; var ql=(d.result&&d.result.quiz_list)||d.quiz_list||[];
     if (d.result && d.result.type==='quiz'){ addQuiz(ql.length?ql:[d.quiz_data]); refreshStatus(); }
     else addMsg(d.final_answer||res.error||'(응답이 없습니다.)','bot');
   }).catch(function(){ if (!U_EXPIRED) addMsg('네트워크 오류가 발생했습니다.','bot'); });
}
function refreshStatus(){
  fetch('/api/units/overview',{headers:H()}).then(uJson).then(function(d){
    var u=(d.units||[]).filter(function(x){return String(x.unit_id)===String(UID);})[0]; if(!u)return;
    var pct=Math.round(u.progress||0);
    document.getElementById('u-pct').textContent=pct+'%';
    document.getElementById('u-ring').style.background='conic-gradient(#6366f1 '+pct+'%,#e8ecf3 '+pct+'%)';
    document.getElementById('u-mastery').textContent=pct+'%';
    var st=(u.weakness==='미측정'||pct<=0)?'대기':(pct>=80?'완료':'학습중');
    document.getElementById('u-state').textContent=st;
    document.getElementById('u-last').textContent=u.last_studied||'미학습';
    var tg=document.getElementById('u-tags'); var ks=u.keywords||[];
    tg.innerHTML=ks.length?ks.map(function(k){return '<span class="u-tag"># '+esc(k)+'</span>';}).join(''):'<span class="u-tag">개념 정보 없음</span>';
  }).catch(function(){});
}
function showBookPdf(n){
  var f=document.getElementById('u-pdf'), em=document.getElementById('u-pdf-empty');
  if(n){ f.src='/api/textbook-book/unit/'+n+'/file?token='+encodeURIComponent(TOKEN); f.style.display='block'; em.style.display='none'; }
  else { f.src=''; f.style.display='none'; em.style.display='flex'; }
}
function loadTextbook(){
  var sel=document.getElementById('u-booksel');
  fetch('/api/textbook-book/manifest',{headers:H()}).then(uJson).then(function(mf){
    var units=(mf&&mf.units)||[];
    if(!units.length){ sel.innerHTML='<option value="">— 분할된 교재 없음 —</option>'; showBookPdf(null); return; }
    var map=(mf&&mf.map)||{};
    var chosen=(map[UID]!=null)?String(map[UID]):'';
    if(!chosen && units.some(function(u){return String(u.n)===String(UID);})) chosen=String(UID);
    sel.innerHTML='<option value="">— 연결 안 됨 —</option>'+units.map(function(u){
      return '<option value="'+u.n+'"'+(String(u.n)===chosen?' selected':'')+'>'+esc(u.label)+' (p'+u.start+'–'+u.end+')</option>'; }).join('');
    showBookPdf(chosen||null);
    var cur=chosen||'';
    sel.addEventListener('change', function(){
      var v=this.value;
      showBookPdf(v||null);
      // 연결(매핑)은 모든 사용자가 같이 쓰는 전역 설정이라 관리자만 바꾼다. 거부되면 화면도 되돌린다 —
      // 예전엔 실패를 조용히 삼켜, 화면엔 바뀐 교재가 보이는데 튜터 답변은 서버의 옛 연결로 나왔다.
      fetch('/api/textbook-book/map',{method:'POST',headers:H(),body:JSON.stringify({tutor_unit:parseInt(UID,10),book_unit:v?parseInt(v,10):0})})
        .then(function(r){
          if (r.status===401){ uExpired(); return; }
          if (r.ok){ cur=v; return; }
          return r.json().catch(function(){ return {}; }).then(function(e){
            sel.value=cur; showBookPdf(cur||null);
            alert('교재 연결을 바꾸지 못했습니다: '+(e.detail||('오류 '+r.status)));
          });
        })
        .catch(function(){ sel.value=cur; showBookPdf(cur||null); alert('교재 연결을 저장하지 못했습니다(네트워크 오류).'); });
    });
  }).catch(function(){ showBookPdf(null); });
}
function init(){
  document.getElementById('u-in').addEventListener('keypress',function(e){ if(e.key==='Enter') uSendInput(); });
  document.getElementById('u-modal-x').onclick=function(){ uModal(false); };
  document.getElementById('u-modal').addEventListener('click',function(e){ if(e.target===this) uModal(false); });
  document.getElementById('u-modal-body').addEventListener('click',function(e){ var c=e.target.closest('.u-card'); if(c) c.classList.toggle('flip'); });
  loadTextbook();
  fetch('/api/unit/focus',{method:'POST',headers:H(),body:JSON.stringify({unit_id:parseInt(UID,10)})})
   .then(uJson).then(function(d){ if(d&&d.message) addMsg(d.message,'bot'); }).catch(function(){});
  refreshStatus();
  var ta=document.getElementById('u-note'), nst=document.getElementById('u-note-st');
  fetch('/api/notes/'+UID,{headers:H()}).then(uJson).then(function(d){ ta.value=(d&&d.content)||''; nst.textContent='자동 저장됨'; }).catch(function(){});
  var nt=null;
  ta.addEventListener('input',function(){ nst.textContent='저장 중…'; if(nt)clearTimeout(nt); nt=setTimeout(function(){
     fetch('/api/notes/'+UID,{method:'POST',headers:H(),body:JSON.stringify({content:ta.value})}).then(uJson).then(function(){nst.textContent='자동 저장됨';}).catch(function(){nst.textContent='저장 실패';});
  },700); });
}
document.addEventListener('DOMContentLoaded', init);
</script>
</body></html>"""


@app.get("/unit/{uid}")
def unit_page(uid: int):
    from fastapi.responses import HTMLResponse
    if not (1 <= uid <= 7):
        raise HTTPException(status_code=404, detail="단원을 찾을 수 없습니다.")
    name = UNIT_KEYWORDS.get(str(uid), {}).get("name", f"{uid}단원")
    html = _UNIT_PAGE_HTML.replace("__UNIT_ID__", str(uid)).replace("__UNIT_NAME__", name)
    return HTMLResponse(inject_topbar(html))


@app.get("/progress")
def get_progress(authorization: Optional[str] = Header(None)):
    """학생의 단원별 학습 현황 조회"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    token = authorization.split(" ", 1)[1]
    email = get_email_from_token(token)
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")

    summary = get_unit_progress_summary(email)
    # 취약 단원에 대한 학습 권고 메시지 생성
    recommendations = []
    for uid in summary.get("weak_units", []):
        uname = UNIT_KEYWORDS.get(uid, {}).get("name", uid)
        recommendations.append(f"{uid}단원 '{uname}'의 집중 복습을 권장합니다.")
    next_id = summary.get("next_recommended")
    if next_id:
        next_name = UNIT_KEYWORDS.get(next_id, {}).get("name", next_id)
        recommendations.append(f"다음 학습 추천: {next_id}단원 '{next_name}'")

    level_info = assess_user_level(summary)
    return {
        "success": True,
        "units": summary["units"],
        "weak_units": summary["weak_units"],
        "next_recommended": summary.get("next_recommended"),
        "recommendations": recommendations,
        "user_level": level_info,
    }


@app.get("/history")
def get_history(authorization: Optional[str] = Header(None)):
    """학생의 대화 이력 조회 (최근 30건)"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    token = authorization.split(" ", 1)[1]
    email = get_email_from_token(token)
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    try:
        conn = get_student_db_connection(email)
        try:
            cur = conn.execute(
                "SELECT question, answer, intention, timestamp "
                "FROM conversations "
                "WHERE intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study') "
                "ORDER BY id DESC LIMIT 30"
            )
            rows = cur.fetchall()
            messages = list(reversed([dict(r) for r in rows]))
        finally:
            conn.close()
        return {"success": True, "messages": messages}
    except Exception as e:
        logger.warning(f"대화 이력 조회 실패 ({email}): {e}")
        return {"success": True, "messages": []}


# ==== CLI 인터페이스 ====
def main():
    print("🎓 BDI Tutor Chat - CLI 모드")
    print("=" * 50)
    print("한국사 AI 튜터와 대화해보세요!")
    print("종료하려면 'quit' 또는 'exit'를 입력하세요.\n")
    
    user_id = "cli_user"
    
    while True:
        try:
            question = input("[You] ").strip()
            
            if question.lower() in ['quit', 'exit', '종료']:
                print("안녕히 가세요!")
                break
                
            if not question:
                print("질문을 입력해주세요.")
                continue
                
            print("AI가 답변을 생성하고 있습니다...")
            results = run_bdi_pipeline(question, user_id)
            
            if "error" in results:
                print(f"오류: {results['error']}")
                continue
                
            # 성공 응답 출력
            print("\n" + "="*50)
            print("[답변]")
            print(f"{results.get('final_answer', '답변을 생성할 수 없습니다.')}")
            
            print("\n🔍 [처리 과정]")
            print(f"의도: {results.get('intention', 'N/A')}")
            print(f"정제된 입력: {results.get('refined_input', 'N/A')}")
            
            result_data = results.get('result', {})
            if result_data.get('type') == 'answer':
                print(f"쿼리: {result_data.get('query', 'N/A')}")
            elif result_data.get('type') == 'desire':
                print(f"목표: {result_data.get('goal', 'N/A')}")
            elif result_data.get('type') == 'task':
                print(f"작업: {result_data.get('task', 'N/A')}")
                print(f"계획: {result_data.get('plan', [])}")
            
            print("="*50 + "\n")
            
        except KeyboardInterrupt:
            print("\n👋 안녕히 가세요!")
            break
        except Exception as e:
            print(f"❌ 예상치 못한 오류가 발생했습니다: {str(e)}")
            continue
    
from fastapi.responses import HTMLResponse

@app.get("/chat", response_class=HTMLResponse)
def chat_page():
    return inject_topbar(r"""
    <!DOCTYPE html>
    <html>
    <head>
        <script src="/static/marked.min.js"></script>
        <script src="/static/purify.min.js"></script>
        <meta charset="utf-8"/>
        <title>BDI Tutor Chat</title>
        <style>
            /*__TOPBAR_CSS__*/
            body {
                font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
                margin: 0;
                padding: 0;
                background-color: #f5f5f5;
            }
            .container {
                width: 100%;
                max-width: none;
                margin: 0;
                background: white;
                border-radius: 0;
                box-shadow: none;
                overflow: hidden;
                display: flex;
                height: calc(100vh - 56px);
            }
            .main-content {
                flex: 1;
                display: flex;
                flex-direction: column;
            }
            .debug-sidebar {
                width: 300px;
                background: #f8f9fa;
                border-left: 2px solid #dee2e6;
                display: none;            /* 기본 숨김 — PDF/개발자 토글 시 노출 */
                flex-direction: column;
                min-height: 0;
            }
            #pdf-section { display:flex; flex-direction:column; flex:1; min-height:0; }
            /* 채팅 상단 토글 바 */
            .chat-header {
                display:flex; gap:16px; align-items:center; flex-shrink:0;
                padding:8px 14px; border-bottom:1px solid #e5e7eb; background:#fff;
            }
            .chat-toggle { display:flex; align-items:center; gap:6px; font-size:12.5px;
                color:#475569; cursor:pointer; user-select:none; }
            .chat-toggle input { cursor:pointer; margin:0; }
            /* 📚 우측 단원 네비게이션 */
            .unit-sidebar {
                width: 300px; background:#fff; border-left:2px solid #dee2e6;
                display:flex; flex-direction:column; overflow:hidden;
            }
            .unit-nav-header {
                background:#f1f5f9; color:#475569; font-weight:700;
                padding:10px 12px; font-size:13px; border-bottom:1px solid #e5e7eb; flex-shrink:0;
            }
            .unit-nav-list { flex:1; overflow-y:auto; padding:8px; }
            .unit-nav-empty { font-size:12px; color:#94a3b8; padding:10px; text-align:center; }
            .unit-card {
                border:1px solid #e5e7eb; border-radius:10px; padding:9px 10px; margin-bottom:7px;
                cursor:pointer; background:#fff; transition:all .15s;
            }
            .unit-card:hover { background:#f8fafc; border-color:#c7d2fe; }
            .unit-card.active { border-color:#667eea; box-shadow:0 0 0 2px rgba(102,126,234,.18); }
            .unit-card-top { display:flex; justify-content:space-between; align-items:center; gap:6px; }
            .unit-card-name { font-size:12.5px; font-weight:600; color:#1f2937; line-height:1.3; }
            .unit-badge { font-size:10px; font-weight:700; padding:1px 6px; border-radius:10px; flex-shrink:0; }
            .unit-badge.강 { background:#e7f0ea; color:#3f7a5a; }
            .unit-badge.중 { background:#f3eede; color:#8a6d3b; }
            .unit-badge.약 { background:#f5e6e6; color:#9b5050; }
            .unit-badge.미측정 { background:#f1f5f9; color:#64748b; }
            .unit-bar { height:7px; background:#eef2f7; border-radius:5px; overflow:hidden; margin:6px 0 4px; }
            .unit-bar > span { display:block; height:100%; background:#667eea; }
            .unit-bar.약 > span { background:#d99a9a; }
            .unit-bar.중 > span { background:#d8b878; }
            .unit-bar.강 > span { background:#86b89c; }
            .unit-meta { font-size:10.5px; color:#94a3b8; display:flex; justify-content:space-between; gap:6px; }
            .unit-rec { font-size:10px; color:#4f46e5; font-weight:700; margin-top:3px; }
            /* 📚 참고 자료(PDF) 패널 */
            .pdf-ref-header {
                background:#f1f5f9; color:#475569; font-weight:700;
                padding:10px 12px; font-size:13px; border-bottom:1px solid #e5e7eb;
            }
            .pdf-ref-hint { font-size:11px; color:#64748b; padding:6px 12px 4px; }
            .pdf-ref-list { flex:1; min-height:60px; overflow-y:auto; padding:4px 8px 10px; }
            .pdf-ref-empty { font-size:12px; color:#94a3b8; padding:8px; text-align:center; }
            .pdf-ref-item {
                display:flex; align-items:flex-start; gap:8px;
                padding:7px 9px; border-radius:8px; cursor:pointer; margin-bottom:4px;
                border:1px solid #e5e7eb; background:#fff; transition:background .15s;
            }
            .pdf-ref-item:hover { background:#f1f5f9; }
            .pdf-ref-item.checked { background:#eef2ff; border-color:#c7d2fe; }
            .pdf-ref-item input { margin-top:3px; cursor:pointer; flex-shrink:0; }
            .pdf-ref-item .pdf-ref-title {
                font-size:12.5px; color:#1f2937; font-weight:600; line-height:1.3; word-break:break-all;
            }
            .pdf-ref-item .pdf-ref-meta { font-size:10.5px; color:#94a3b8; margin-top:2px; }
            /* 🔧 개발자 보기 (접이식) */
            .dev-panel { border-top:1px solid #e5e7eb; flex-shrink:0; }
            .dev-panel-header {
                cursor:pointer; user-select:none; padding:9px 12px;
                font-size:12px; font-weight:700; color:#64748b; background:#f8fafc;
                display:flex; justify-content:space-between; align-items:center;
            }
            .dev-panel-header:hover { background:#f1f5f9; }
            .dev-caret { transition:transform .15s; }
            .dev-panel:not(.collapsed) .dev-caret { transform:rotate(90deg); }
            .dev-panel.collapsed .dev-panel-body { display:none; }
            .dev-panel-body { max-height:340px; overflow-y:auto; }
            #chat-box {
                border: none;
                padding: 20px;
                overflow-y: auto;
                background: #fafafa;
                flex: 1;
                min-height: 0;
            }
            .message {
                margin: 10px 0;
                padding: 10px 15px;
                border-radius: 15px;
                max-width: 80%;
                word-wrap: break-word;
            }
            .user { 
                background: #007bff;
                color: white;
                margin-left: auto;
                text-align: right;
            }
            .bot { 
                background: #e9ecef;
                color: #333;
                margin-right: auto;
            }
            .error {
                background: #dc3545;
                color: white;
            }
            .input-area {
                padding: 20px;
                border-top: 1px solid #eee;
                display: flex;
                gap: 10px;
            }
            #user-input {
                flex: 1;
                padding: 12px 15px;
                border: 1px solid #ddd;
                border-radius: 25px;
                outline: none;
                font-size: 14px;
            }
            #user-input:focus {
                border-color: #007bff;
                box-shadow: 0 0 0 2px rgba(0,123,255,0.25);
            }
            .send-btn {
                padding: 12px 25px;
                background: #007bff;
                color: white;
                border: none;
                border-radius: 25px;
                cursor: pointer;
                font-weight: bold;
                transition: background 0.3s;
            }
            .send-btn:hover {
                background: #0056b3;
            }
            .send-btn:disabled {
                background: #6c757d;
                cursor: not-allowed;
            }
            .loading {
                display: none;
                text-align: center;
                color: #666;
                font-style: italic;
            }
            .debug-sidebar-header {
                background: #495057;
                color: white;
                padding: 10px;
                text-align: center;
                font-weight: bold;
            }
            .debug-info {
                display: grid;
                grid-template-columns: 1fr;
                gap: 8px;
                margin: 10px;
            }
            .debug-item {
                background: #e9ecef;
                padding: 6px;
                border-radius: 3px;
                border-left: 3px solid #007bff;
                font-size: 11px;
            }
            .debug-item strong {
                color: #495057;
            }
            .debug-log {
                background: #000;
                color: #00ff00;
                padding: 10px;
                border-radius: 5px;
                margin: 10px;
                white-space: pre-wrap;
                word-wrap: break-word;
                height: 200px;
                overflow-y: auto;
                font-family: 'Courier New', monospace;
                font-size: 12px;
                line-height: 1.4;
            }
            .assessment-section {
                margin: 10px;
                border: 1px solid #ced4da;
                border-radius: 5px;
                overflow: hidden;
            }
            .assessment-section-title {
                background: #6f42c1;
                color: white;
                padding: 6px 10px;
                font-size: 12px;
                font-weight: bold;
            }
            .assessment-item {
                background: #f1f0fb;
                padding: 5px 8px;
                border-bottom: 1px solid #e0daf5;
                font-size: 11px;
                word-break: break-word;
            }
            .assessment-item:last-child { border-bottom: none; }
            .assessment-item strong { color: #5a3e8c; }
            .assessment-tag {
                display: inline-block;
                background: #6f42c1;
                color: white;
                border-radius: 10px;
                padding: 1px 7px;
                font-size: 10px;
                margin: 1px;
            }
            .assessment-tag.weak { background: #dc3545; }
            .assessment-tag.ok { background: #28a745; }
            
            /* 퀴즈 스타일링 */
            .quiz-container {
                background: white;
                border: 2px solid #e0e0e0;
                border-radius: 8px;
                padding: 20px;
                margin: 10px 0;
                box-shadow: 0 2px 8px rgba(0,0,0,0.1);
                max-width: 100%;
            }
            
            .quiz-title {
                font-weight: bold;
                font-size: 16px;
                color: #334155;
                margin-bottom: 15px;
                border-bottom: 2px solid #667eea;
                padding-bottom: 8px;
            }

            .quiz-question {
                color: #334155;
                font-size: 15px;
                font-weight: 500;
                margin-bottom: 15px;
                line-height: 1.4;
            }
            
            .quiz-options {
                display: grid;
                grid-template-columns: 1fr 1fr;
                gap: 8px;
                margin-bottom: 15px;
            }
            
            .quiz-option {
                display: flex;
                align-items: center;
                padding: 8px 12px;
                background: #f8f9fa;
                border: 1px solid #dee2e6;
                border-radius: 4px;
                font-size: 14px;
                transition: background-color 0.2s;
            }
            
            .quiz-option:hover {
                background: #e9ecef;
            }
            
            .quiz-option.selected {
                background: #eef1f8;
                border-color: #c7d2fe;
            }

            .quiz-option.correct {
                background: #e7f0ea;
                border-color: #a9cdb8;
            }

            .quiz-option.incorrect {
                background: #f5e6e6;
                border-color: #e0b4b4;
            }

            .quiz-option-number {
                background: #667eea;
                color: white;
                border-radius: 50%;
                width: 24px;
                height: 24px;
                display: flex;
                align-items: center;
                justify-content: center;
                font-size: 12px;
                font-weight: bold;
                margin-right: 10px;
                flex-shrink: 0;
            }
            
            .quiz-option.correct .quiz-option-number {
                background: #5a9e78;
            }

            .quiz-option.incorrect .quiz-option-number {
                background: #c06868;
            }
            
            .quiz-result {
                margin-top: 15px;
                padding: 15px;
                border-radius: 8px;
                border: 2px solid #dee2e6;
            }
            
            .quiz-feedback {
                margin-bottom: 15px;
                padding: 10px;
                border-radius: 5px;
                font-weight: bold;
                text-align: center;
            }
            
            .quiz-feedback.correct {
                background: #e7f0ea;
                border: 1px solid #a9cdb8;
                color: #3f7a5a;
            }

            .quiz-feedback.incorrect {
                background: #f5e6e6;
                border: 1px solid #e0b4b4;
                color: #9b5050;
            }
            
            .quiz-answer {
                background: #e9ecef;
                border: 1px solid #dee2e6;
                border-radius: 4px;
                padding: 10px;
                font-size: 14px;
            }
            
            .quiz-answer-label {
                font-weight: bold;
                color: #495057;
                margin-bottom: 5px;
            }
            
            .quiz-answer-content {
                color: #6c757d;
            }
            
            .quiz-user-answer {
                background: #fff3cd;
                border: 1px solid #ffc107;
                border-radius: 4px;
                padding: 10px;
                margin-bottom: 10px;
                font-size: 14px;
            }
            
            .feedback-submitted {
                text-align: center;
            }
            
            .feedback-score {
                font-size: 18px;
                font-weight: bold;
                margin-bottom: 8px;
                color: #007bff;
            }
            
            .feedback-result {
                font-size: 16px;
                font-weight: bold;
                margin-bottom: 8px;
            }
            
            .feedback-detail {
                font-size: 14px;
                line-height: 1.5;
                margin-top: 10px;
                padding: 10px;
                background: #f8f9fa;
                border-radius: 4px;
            }
            
            .quiz-next-btn {
                background: #dc3545;
                color: white;
                border: none;
                border-radius: 50%;
                width: 50px;
                height: 50px;
                font-size: 12px;
                font-weight: bold;
                cursor: pointer;
                float: right;
                margin-top: 10px;
                transition: background-color 0.3s;
            }
            
            .quiz-next-btn:hover {
                background: #c82333;
            }
            
            /* 주관식 문제 스타일링 */
            .quiz-subjective-area {
                margin: 15px 0;
            }
            
            .quiz-subjective-input {
                width: 100%;
                padding: 12px;
                border: 2px solid #dee2e6;
                border-radius: 8px;
                font-size: 14px;
                font-family: inherit;
                resize: vertical;
                min-height: 100px;
                box-sizing: border-box;
            }
            
            .quiz-subjective-input:focus {
                outline: none;
                border-color: #007bff;
                box-shadow: 0 0 0 3px rgba(0,123,255,0.25);
            }
            
            .quiz-submit-btn {
                margin-top: 10px;
                padding: 10px 20px;
                background: #007bff;
                color: white;
                border: none;
                border-radius: 8px;
                font-size: 14px;
                font-weight: bold;
                cursor: pointer;
                transition: background-color 0.3s;
            }
            
            .quiz-submit-btn:hover {
                background: #0056b3;
            }
            
            .quiz-submit-btn:disabled {
                background: #6c757d;
                cursor: not-allowed;
            }

            /* 인증 영역 스타일링 */
            .auth-area {
                display: flex;
                align-items: center;
                gap: 8px;
                padding: 10px 20px 0 20px;
            }
            .auth-input {
                padding: 6px 10px;
                border-radius: 16px;
                border: 1px solid #ddd;
                font-size: 12px;
            }
            /* ── 로그인 페이지 ────────────────────────────── */
            #login-page {
                position: fixed; inset: 0;
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                display: flex; align-items: center; justify-content: center;
                z-index: 9999;
            }
            .login-card {
                background: white;
                border-radius: 16px;
                padding: 40px 48px;
                width: 380px;
                box-shadow: 0 20px 60px rgba(0,0,0,0.3);
                text-align: center;
            }
            .login-card .logo { font-size: 48px; margin-bottom: 8px; }
            .login-card h2 { margin: 0 0 4px; color: #333; font-size: 22px; }
            .login-card .subtitle { color: #888; font-size: 13px; margin-bottom: 28px; }
            .login-tabs {
                display: flex; border-radius: 8px; overflow: hidden;
                border: 1px solid #dee2e6; margin-bottom: 24px;
            }
            .login-tab-btn {
                flex: 1; padding: 10px; border: none; background: white;
                cursor: pointer; font-size: 14px; font-weight: 500;
                color: #6c757d; transition: all 0.2s;
            }
            .login-tab-btn.active {
                background: #667eea; color: white;
            }
            .login-form-group { margin-bottom: 14px; text-align: left; }
            .login-form-group label { font-size: 12px; color: #555; display: block; margin-bottom: 4px; }
            .login-input {
                width: 100%; padding: 11px 14px; border: 1px solid #dee2e6;
                border-radius: 8px; font-size: 14px; box-sizing: border-box;
                outline: none; transition: border-color 0.2s;
            }
            .login-input:focus { border-color: #667eea; box-shadow: 0 0 0 3px rgba(102,126,234,0.15); }
            .login-submit-btn {
                width: 100%; padding: 12px; border: none;
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                color: white; border-radius: 8px; font-size: 15px; font-weight: bold;
                cursor: pointer; margin-top: 8px; transition: opacity 0.2s;
            }
            .login-submit-btn:hover { opacity: 0.9; }
            .login-submit-btn:disabled { opacity: 0.6; cursor: not-allowed; }
            .login-error { color: #dc3545; font-size: 12px; margin-top: 10px; min-height: 18px; }
            .login-success { color: #28a745; font-size: 12px; margin-top: 10px; min-height: 18px; }
            /* ── 제안 칩 ────────────────────────────────────── */
            .suggestion-chips {
                display: flex; flex-wrap: wrap; gap: 8px;
                padding: 8px 0 12px 4px; max-width: 85%;
            }
            .suggestion-chip {
                padding: 7px 15px;
                background: white;
                border: 1.5px solid #667eea;
                color: #667eea;
                border-radius: 20px;
                font-size: 13px;
                cursor: pointer;
                transition: all 0.18s;
                white-space: nowrap;
                font-family: inherit;
            }
            .suggestion-chip:hover {
                background: #667eea; color: white;
                transform: translateY(-1px);
                box-shadow: 0 3px 8px rgba(102,126,234,0.35);
            }
            /* ── 이전 대화 구분선 ─────────────────────────── */
            .history-separator {
                text-align: center; font-size: 11px; color: #aaa;
                background: transparent !important; box-shadow: none !important;
                padding: 4px 0 !important; margin: 4px 0;
            }
            /* ── 수준 배지 ──────────────────────────────────── */
            .level-badge {
                display: inline-flex; align-items: center; gap: 4px;
                padding: 3px 10px; border-radius: 12px;
                font-size: 12px; font-weight: bold;
                border: 1.5px solid;
            }
            .level-badge.beginner     { background:#e8f5e9; color:#2e7d32; border-color:#a5d6a7; }
            .level-badge.intermediate { background:#e3f2fd; color:#1565c0; border-color:#90caf9; }
            .level-badge.advanced     { background:#fff3e0; color:#e65100; border-color:#ffcc80; }
            .level-bar-wrap { display:flex; align-items:center; gap:6px; margin-top:4px; }
            .level-bar-bg { flex:1; height:6px; background:#e0e0e0; border-radius:3px; }
            .level-bar-fill { height:100%; border-radius:3px;
                background:linear-gradient(90deg,#667eea,#764ba2); transition:width 0.5s; }
            /* ── 앱 상단 사용자 바 ─────────────────────────── */
        </style>
        <!-- 튜터 채팅 개편: 본문은 라이트 전용(다크 mivis-theme 미로딩). 헤더는 TOPBAR_CSS로 유지 -->
        <!-- 튜터 채팅: 헤더(topbar) 제외하고 회색-흰색 라이트 톤 -->
        <style>
        html, body { background:#eef1f5 !important; }   /* 본문 주변 여백 = 연한 회색 */
        /* 메인 앱 컨테이너 = 흰 카드 */
        #app-container.container { background:#fff !important; color:#1f2937 !important; border:none !important;
                                   border-radius:0 !important; box-shadow:none !important;
                                   width:100% !important; max-width:none !important; margin:0 !important;
                                   height:calc(100vh - 56px) !important; }
        /* 좌측 디버그/학습분석 사이드바 — 흰색 + 우측 실선 */
        .debug-sidebar { background:#fafbfc !important; color:#1f2937 !important;
                         border-left:none !important; border-right:1px solid #e2e8f0 !important; }
        .debug-sidebar-header { background:#f1f5f9 !important; color:#475569 !important; border-bottom:1px solid #e5e7eb !important; }
        .debug-info, .debug-item { background:#fff !important; color:#1f2937 !important; border-left:2px solid #667eea !important; }
        .debug-item strong, .debug-item label, .assessment-item strong { color:#475569 !important; }
        .debug-item span, .debug-info span, .assessment-item span { color:#1f2937 !important; }
        .debug-log { background:#f1f5f9 !important; color:#334155 !important; border:1px solid #e5e7eb !important; }
        .assessment-section { background:#fff !important; border:1px solid #e5e7eb !important; }
        .assessment-section-title { background:#f1f5f9 !important; color:#475569 !important; border-bottom:1px solid #e5e7eb !important; }
        .assessment-item { background:transparent !important; color:#1f2937 !important; border-bottom:1px solid #f0f2f5 !important; }
        .assessment-tag { background:#eef1f8 !important; color:#475569 !important; border:1px solid #dbe1f3 !important; }
        .assessment-tag.weak { background:#fee2e2 !important; color:#991b1b !important; border-color:#fca5a5 !important; }
        .assessment-tag.ok { background:#d1fae5 !important; color:#065f46 !important; border-color:#6ee7b7 !important; }
        /* 중앙 채팅 영역 */
        .main-content { background:#fff !important; border:none !important; border-radius:0 !important; box-shadow:none !important; }
        #chat-box, .chat-box { background:#fff !important; }
        .message.bot, .bot, .assistant, [class*="bot-bubble"], [class*="assistant"] {
            background:#f1f5f9 !important; color:#1f2937 !important; border:1px solid #e5e7eb !important; border-left:2px solid #667eea !important; }
        .message.bot *, .bot *, .assistant * { color:#1f2937 !important; }
        .message.user, .user, .user-message, [class*="user-bubble"] {
            background:#667eea !important; color:#fff !important; border:none !important; }
        .message.user *, .user * { color:#fff !important; }
        .message.bot a { color:#2563eb !important; }
        .message.bot code, .message.bot pre { background:#eef2f7 !important; }
        /* 말풍선: 내용 크기에 맞게(짧으면 작게), 좌/우 정렬 */
        .message { width:fit-content !important; max-width:76% !important; }
        .message.user { margin-left:auto !important; margin-right:0 !important; }
        .message.bot { margin-right:auto !important; margin-left:0 !important; }
        .message.history-separator { width:100% !important; max-width:none !important; text-align:center !important;
            background:transparent !important; border:none !important; color:#94a3b8 !important; }
        /* 퀴즈 메시지는 넓게 + 한 줄에 2문제(그리드) */
        .message.quiz-msg { width:98% !important; max-width:1120px !important;
            background:transparent !important; border:none !important; padding:0 !important; }
        .quiz-set { display:grid !important; grid-template-columns:1fr 1fr !important; gap:14px !important; align-items:start !important; }
        .message.error, .error { background:#fee2e2 !important; color:#991b1b !important; border:1px solid #fca5a5 !important; }
        .loading { color:#94a3b8 !important; }
        /* 입력 영역 */
        .input-area { background:#fff !important; border-top:1px solid #e5e7eb !important; }
        #user-input { background:#fff !important; color:#1f2937 !important; border:1px solid #cbd5e1 !important; }
        #user-input::placeholder { color:#94a3b8 !important; }
        .send-btn { background:#667eea !important; color:#fff !important; border:1px solid #667eea !important; }
        .send-btn:hover { background:#5568d3 !important; }
        /* 로그인 카드 — 본문이 밝아졌으니 함께 라이트로 */
        .login-card { background:#fff !important; color:#1f2937 !important; border:1px solid #e2e8f0 !important;
                      box-shadow:0 4px 24px rgba(0,0,0,0.08) !important; }
        .login-card h2, .login-card .logo { color:#1f2937 !important; }
        .login-card .subtitle, .subtitle { color:#64748b !important; }
        .login-tabs, .login-form-group { background:transparent !important; border:none !important; box-shadow:none !important; }
        .login-form-group label { color:#475569 !important; }
        .login-tab-btn { background:#f1f5f9 !important; color:#64748b !important; border:1px solid #e2e8f0 !important; }
        .login-tab-btn.active { background:#667eea !important; color:#fff !important; border-color:#667eea !important; }
        .login-card input, .login-input { background:#fff !important; color:#1f2937 !important; border:1px solid #cbd5e1 !important; }
        .login-card input::placeholder, .login-input::placeholder { color:#94a3b8 !important; }
        .login-submit-btn { background:#667eea !important; color:#fff !important; border:1px solid #667eea !important; }
        .login-error { color:#dc2626 !important; }
        /* ── 우측 단원 네비게이션 (다크 [class*="-sidebar"]/[class$="-card"] 다시 라이트로) ── */
        .unit-sidebar { background:#fff !important; border-left:1px solid #e2e8f0 !important; color:#1f2937 !important; }
        .unit-nav-header, .pdf-ref-header { background:#f1f5f9 !important; color:#475569 !important;
            border-bottom:1px solid #e5e7eb !important; letter-spacing:0 !important; text-transform:none !important; }
        .unit-nav-empty, .unit-meta { color:#94a3b8 !important; }
        .unit-card { background:#fff !important; border:1px solid #e5e7eb !important; color:#1f2937 !important; }
        .unit-card:hover { background:#f8fafc !important; border-color:#c7d2fe !important; }
        .unit-card.active { border-color:#667eea !important; box-shadow:0 0 0 2px rgba(102,126,234,.18) !important; }
        .unit-card-name { color:#1f2937 !important; }
        .unit-rec { color:#4f46e5 !important; }
        .unit-bar { background:#eef2f7 !important; }
        .unit-bar > span { background:#667eea !important; }
        .unit-bar.약 > span { background:#d99a9a !important; }
        .unit-bar.중 > span { background:#d8b878 !important; }
        .unit-bar.강 > span { background:#86b89c !important; }
        .unit-badge.강 { background:#e7f0ea !important; color:#3f7a5a !important; }
        .unit-badge.중 { background:#f3eede !important; color:#8a6d3b !important; }
        .unit-badge.약 { background:#f5e6e6 !important; color:#9b5050 !important; }
        .unit-badge.미측정 { background:#f1f5f9 !important; color:#64748b !important; }

        /* ── 퀴즈 — 라이트 톤 (다크 .quiz-*/teal/pink override) ── */
        .quiz-container, [class*="quiz"] { background:#fff !important; border:1px solid #e5e7eb !important;
            border-left:2px solid #667eea !important; color:#1f2937 !important; }
        .quiz-title { color:#334155 !important; border-bottom:2px solid #667eea !important; }
        .quiz-question { color:#334155 !important; }
        .quiz-option { background:#f8fafc !important; border:1px solid #e5e7eb !important; color:#1f2937 !important; }
        .quiz-option:hover { background:#eef1f8 !important; border-color:#c7d2fe !important; color:#1f2937 !important; }
        .quiz-option.selected { background:#eef1f8 !important; border-color:#c7d2fe !important; color:#1f2937 !important; }
        .quiz-option.correct { background:#e7f0ea !important; border-color:#a9cdb8 !important; color:#3f7a5a !important; }
        .quiz-option.incorrect, .quiz-option.wrong { background:#f5e6e6 !important; border-color:#e0b4b4 !important; color:#9b5050 !important; }
        .quiz-option-number, .message.bot .quiz-option-number { background:#667eea !important; color:#fff !important; }
        .quiz-option.correct .quiz-option-number { background:#5a9e78 !important; }
        .quiz-option.incorrect .quiz-option-number { background:#c06868 !important; }
        .quiz-result { background:#fff !important; border:1px solid #e5e7eb !important; }
        .quiz-feedback.correct { background:#e7f0ea !important; border:1px solid #a9cdb8 !important; color:#3f7a5a !important; }
        .quiz-feedback.incorrect { background:#f5e6e6 !important; border:1px solid #e0b4b4 !important; color:#9b5050 !important; }
        .quiz-answer { background:#f1f5f9 !important; border:1px solid #e5e7eb !important; color:#1f2937 !important; }
        .quiz-subjective-input { background:#fff !important; color:#1f2937 !important; border:1px solid #cbd5e1 !important; }
        .quiz-next-btn, .quiz-submit-btn { background:#667eea !important; color:#fff !important; border:1px solid #667eea !important; }
        /* 높은 우선순위(#chat-box 스코프)로 다크 테마를 확실히 덮어 라이트 보장 */
        #chat-box .quiz-container, #chat-box [class*="quiz"] {
            background:#fff !important; color:#1f2937 !important; border-color:#e5e7eb !important; }
        #chat-box .quiz-title { color:#334155 !important; background:transparent !important; }
        #chat-box .quiz-question { color:#0f172a !important; background:transparent !important; }
        #chat-box .quiz-options, #chat-box .quiz-subjective-area, #chat-box .quiz-result { background:transparent !important; }
        #chat-box .quiz-option { background:#f8fafc !important; color:#1f2937 !important; }
        #chat-box .quiz-option span { color:#1f2937 !important; }
        #chat-box .quiz-option.correct { background:#e7f0ea !important; }
        #chat-box .quiz-option.incorrect, #chat-box .quiz-option.wrong { background:#f5e6e6 !important; }
        #chat-box .quiz-option-number { background:#667eea !important; color:#fff !important; }
        /* 3문제 세트: 문제별 '다음'(빨간 원형 float) 숨기고, 맨 아래 '더 풀기' 하나로 */
        .quiz-set { display:flex; flex-direction:column; gap:14px; }
        .quiz-set .quiz-next-btn { display:none !important; }
        .quiz-more-wrap { text-align:center; margin:10px 0 2px; }
        .quiz-more-btn { background:#eef1f8 !important; color:#4f46e5 !important; border:1px solid #c7d2fe !important;
            border-radius:18px !important; padding:7px 18px !important; font-size:13px !important;
            font-weight:600 !important; cursor:pointer !important; float:none !important;
            width:auto !important; height:auto !important; }
        .quiz-more-btn:hover { background:#e0e7ff !important; }

        /* ===================== 튜터 채팅 개편 ===================== */
        .agent-panel, .status-panel { display:flex !important; flex-direction:column; background:#fff !important; min-height:0; }
        .agent-panel { width:300px !important; border-right:1px solid #e8ecf3 !important; }
        .status-panel { width:330px !important; border-left:1px solid #e8ecf3 !important; }
        .panel-head { padding:16px 16px 12px; font-weight:800; font-size:14px; color:#1f2937; flex-shrink:0; }
        .agent-scroll, .status-scroll { flex:1; overflow-y:auto; padding:0 12px 12px; min-height:0; }
        .agent-card { border:1px solid #e8ecf3; border-radius:14px; padding:12px 13px; margin-bottom:10px; cursor:pointer; background:#fff; transition:all .15s; }
        .agent-card:hover { border-color:#c7d2fe; box-shadow:0 2px 10px rgba(99,102,241,.08); }
        .agent-card.active, .agent-card.overview { background:#f5f6ff; }
        .agent-card.active { border-color:#6366f1; }
        .agent-top { display:flex; align-items:center; gap:10px; }
        .agent-ico { width:38px; height:38px; border-radius:11px; display:flex; align-items:center; justify-content:center; font-size:18px; background:#eef1ff; flex-shrink:0; }
        .agent-name { font-weight:700; font-size:13.5px; color:#1f2937; }
        .agent-badge { font-size:10px; background:#e0e7ff; color:#4f46e5; border-radius:8px; padding:1px 7px; margin-left:4px; }
        .agent-desc { font-size:12px; color:#64748b; margin-top:7px; line-height:1.45; }
        .agent-online { font-size:11px; color:#16a34a; margin-top:8px; display:flex; align-items:center; gap:5px; }
        .agent-online i { width:7px; height:7px; border-radius:50%; background:#22c55e; display:inline-block; }
        .agent-group-title { font-size:12px; font-weight:700; color:#94a3b8; margin:6px 2px 10px; }
        .agent-row { display:flex; align-items:center; gap:10px; border:1px solid #e8ecf3; border-radius:12px; padding:10px 11px; margin-bottom:8px; cursor:pointer; background:#fff; transition:all .15s; }
        .agent-row:hover { border-color:#c7d2fe; background:#fafbff; }
        .agent-row.active { border-color:#6366f1; background:#f5f6ff; }
        .agent-row .ai { width:34px; height:34px; border-radius:10px; display:flex; align-items:center; justify-content:center; font-size:15px; flex-shrink:0; }
        .agent-row .am { min-width:0; flex:1; }
        .agent-row .an { font-weight:700; font-size:12.5px; color:#1f2937; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
        .agent-row .ad { font-size:11px; color:#94a3b8; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
        .agent-row .ao { width:7px; height:7px; border-radius:50%; background:#22c55e; flex-shrink:0; }
        .agent-tip { background:#f5f6ff; border:1px solid #e0e7ff; border-radius:12px; padding:11px; margin-top:6px; }
        .agent-tip b { font-size:12px; color:#4f46e5; } .agent-tip p { font-size:11.5px; color:#64748b; margin:6px 0 0; line-height:1.5; }
        .agent-empty { font-size:12px; color:#94a3b8; padding:8px; text-align:center; }
        /* 중앙 */
        .chat-panel { flex:1; display:flex; flex-direction:column; min-width:0; background:#fff !important; }
        .chat-tabs { display:flex; gap:8px; padding:14px 18px 0; flex-shrink:0; }
        .ctab { background:#f1f5f9; border:1px solid #e8ecf3; color:#64748b; border-radius:10px; padding:8px 16px; font-size:13px; font-weight:600; cursor:pointer; }
        .ctab.active { background:#eef1ff; color:#4f46e5; border-color:#c7d2fe; }
        .tab-pane { flex:1; display:flex; flex-direction:column; min-height:0; padding:14px 18px 0; }
        .agent-greeting { display:flex; gap:12px; align-items:center; background:#f7f8ff; border:1px solid #e8ecf3; border-radius:14px; padding:14px 16px; flex-shrink:0; }
        .ag-avatar { width:40px; height:40px; border-radius:50%; background:#e0e7ff; display:flex; align-items:center; justify-content:center; font-size:20px; flex-shrink:0; }
        .ag-text b { color:#1f2937; font-size:14px; } .ag-text #ag-sub { color:#64748b; font-size:12.5px; margin-top:3px; }
        .quick-actions { flex-shrink:0; margin-top:12px; }
        .qa-title { font-size:13px; font-weight:700; color:#475569; margin-bottom:8px; }
        .qa-grid { display:grid; grid-template-columns:repeat(4,1fr); gap:10px; }
        .qa-card { display:flex; flex-direction:column; align-items:flex-start; gap:3px; background:#fff; border:1px solid #e8ecf3; border-radius:12px; padding:11px 12px; cursor:pointer; text-align:left; transition:all .15s; }
        .qa-card:hover { border-color:#c7d2fe; box-shadow:0 2px 10px rgba(99,102,241,.08); }
        .qa-card b { font-size:12.5px; color:#1f2937; } .qa-card span { font-size:11px; color:#94a3b8; }
        #chat-box { flex:1; overflow-y:auto; padding:14px 0; min-height:0; background:transparent !important; }
        .input-area { flex-shrink:0; border-top:1px solid #eef0f4 !important; }
        .note-head { font-weight:700; color:#1f2937; padding:4px 0 10px; flex-shrink:0; }
        #note-area { flex:1; width:100%; border:1px solid #cbd5e1; border-radius:12px; padding:14px; font-size:14px; line-height:1.6; resize:none; outline:none; min-height:0; }
        #note-area:focus { border-color:#6366f1; box-shadow:0 0 0 2px rgba(99,102,241,.15); }
        .note-status { flex-shrink:0; font-size:11.5px; color:#94a3b8; padding:6px 2px; }
        /* 우측 학습현황 */
        .status-ring-row { display:flex; align-items:center; gap:14px; padding:6px 16px 14px; flex-shrink:0; }
        .prog-ring { width:88px; height:88px; border-radius:50%; flex-shrink:0; display:flex; align-items:center; justify-content:center; background:conic-gradient(#6366f1 0%, #e8ecf3 0); }
        .prog-ring-inner { width:66px; height:66px; border-radius:50%; background:#fff; display:flex; flex-direction:column; align-items:center; justify-content:center; }
        .prog-ring-inner b { font-size:17px; color:#4f46e5; } .prog-ring-inner small { font-size:9px; color:#94a3b8; }
        .ring-legend { font-size:12px; color:#475569; display:flex; flex-direction:column; gap:7px; flex:1; }
        .ring-legend div { display:flex; align-items:center; gap:7px; } .ring-legend b { color:#1f2937; margin-left:auto; }
        .ldot { width:9px; height:9px; border-radius:50%; display:inline-block; }
        .ldot.done { background:#22c55e; } .ldot.prog { background:#6366f1; } .ldot.wait { background:#cbd5e1; }
        .status-tabs { display:flex; gap:6px; padding:0 16px 10px; flex-shrink:0; }
        .stab { flex:1; background:#f1f5f9; border:1px solid #e8ecf3; color:#64748b; border-radius:10px; padding:7px; font-size:12.5px; font-weight:600; cursor:pointer; }
        .stab.active { background:#eef1ff; color:#4f46e5; border-color:#c7d2fe; }
        .unit-stat { border:1px solid #e8ecf3; border-radius:12px; padding:11px 12px; margin-bottom:9px; }
        .unit-stat-top { display:flex; justify-content:space-between; align-items:center; gap:6px; }
        .unit-stat-name { font-size:12.5px; font-weight:700; color:#1f2937; }
        .unit-stat-badge { font-size:10px; font-weight:700; border-radius:8px; padding:2px 8px; flex-shrink:0; }
        .unit-stat-badge.done { background:#dcfce7; color:#166534; }
        .unit-stat-badge.prog { background:#eef1ff; color:#4f46e5; }
        .unit-stat-badge.wait { background:#f1f5f9; color:#94a3b8; }
        .unit-stat-meta { font-size:11px; color:#94a3b8; margin:8px 0 5px; }
        .unit-stat-bar { height:6px; background:#eef2f7; border-radius:4px; overflow:hidden; }
        .unit-stat-bar > span { display:block; height:100%; background:#6366f1; }
        .status-more { flex-shrink:0; margin:10px 16px 14px; background:#f5f6ff; color:#4f46e5; border:1px solid #e0e7ff; border-radius:12px; padding:11px; font-size:13px; font-weight:600; cursor:pointer; }
        .status-more:hover { background:#e0e7ff; }
        .hist-item { border-bottom:1px solid #f0f2f5; padding:9px 2px; font-size:12px; }
        .hist-item .hq { color:#1f2937; font-weight:600; } .hist-item .ha { color:#94a3b8; margin-top:2px; }
        /* 퀴즈: 세로 스택(전체폭) + 옵션 가로 pill (목업) */
        .quiz-set { display:flex !important; grid-template-columns:none !important; flex-direction:column !important; gap:16px !important; }
        #chat-box .quiz-options { display:flex !important; flex-wrap:wrap !important; gap:8px !important; }
        #chat-box .quiz-option { flex:1 1 0 !important; min-width:130px !important; }

        /* 드래그 선택 가독성 */
        ::selection { background:rgba(125,211,252,0.6) !important; color:#1f2937 !important; }
        ::-moz-selection { background:rgba(125,211,252,0.6) !important; color:#1f2937 !important; }
        </style>
    </head>
    <body>
        <!--__TOPBAR_HTML__-->
        <!-- ── 로그인 페이지 ── -->
        <div id="login-page">
            <div class="login-card">
                <div class="logo">🎓</div>
                <h2>BDI Tutor</h2>
                <p class="subtitle">한국사능력검정시험 AI 튜터</p>

                <div class="login-tabs">
                    <button class="login-tab-btn active" id="tab-login-btn" onclick="switchTab('login')">로그인</button>
                    <button class="login-tab-btn" id="tab-signup-btn" onclick="switchTab('signup')">회원가입</button>
                </div>

                <!-- 로그인 폼 -->
                <div id="login-form-section">
                    <div class="login-form-group">
                        <label>이메일</label>
                        <input type="email" id="login-email" class="login-input" placeholder="example@email.com" />
                    </div>
                    <div class="login-form-group">
                        <label>비밀번호</label>
                        <input type="password" id="login-password" class="login-input" placeholder="비밀번호 입력" />
                    </div>
                    <button class="login-submit-btn" id="login-submit-btn" onclick="doLogin()">로그인</button>
                    <p class="login-error" id="login-msg"></p>
                </div>

                <!-- 회원가입 폼 -->
                <div id="signup-form-section" style="display:none">
                    <div class="login-form-group">
                        <label>이메일</label>
                        <input type="email" id="signup-email" class="login-input" placeholder="example@email.com" />
                    </div>
                    <div class="login-form-group">
                        <label>비밀번호 (4자 이상)</label>
                        <input type="password" id="signup-password" class="login-input" placeholder="비밀번호 입력" />
                    </div>
                    <button class="login-submit-btn" id="signup-submit-btn" onclick="doSignup()">회원가입</button>
                    <p class="login-error" id="signup-msg"></p>
                </div>
            </div>
        </div>

        <!-- ── 메인 앱 (로그인 후 표시) ── -->
        <div id="app-container" class="container" style="display:none">
            <!-- 좌측: 학습 에이전트 선택 -->
            <aside class="agent-panel">
                <div class="panel-head">✨ 학습 에이전트 선택</div>
                <div class="agent-scroll">
                    <div class="agent-card overview active" data-agent="overview" onclick="selectAgent('overview', this)">
                        <div class="agent-top">
                            <div class="agent-ico ov">🤖</div>
                            <div class="agent-name">Overview Agent <span class="agent-badge">추천</span></div>
                        </div>
                        <div class="agent-desc">모든 단원을 아우르는 전반적인 학습 설계와 통합적 조언을 제공해요.</div>
                        <div class="agent-online"><i></i> 온라인</div>
                    </div>
                    <div class="agent-group-title">단원별 전문 Agent</div>
                    <div id="agent-list"><div class="agent-empty">불러오는 중…</div></div>
                    <div class="agent-tip">
                        <b>💡 활용 팁</b>
                        <p>복합적인 질문은 Overview Agent에게, 특정 단원은 해당 전문 Agent에게 물어보세요!</p>
                    </div>
                </div>
            </aside>

            <!-- 중앙: 탭(대화/PDF참고/필기) + 채팅 -->
            <section class="chat-panel">
                <div class="chat-tabs">
                    <button class="ctab active" data-tab="chat" onclick="switchChatTab('chat')">💬 대화</button>
                    <button class="ctab" data-tab="pdf" onclick="switchChatTab('pdf')">📄 PDF 참고</button>
                    <button class="ctab" data-tab="note" onclick="switchChatTab('note')">📝 필기 모드</button>
                </div>

                <div class="tab-pane" id="pane-chat">
                    <div class="agent-greeting" id="agent-greeting">
                        <div class="ag-avatar">👋</div>
                        <div class="ag-text">
                            <b id="ag-title">안녕하세요! 저는 Overview Agent입니다.</b>
                            <div id="ag-sub">전체 단원을 연결하여 학습 목표 달성을 도와드릴게요.</div>
                        </div>
                    </div>
                    <div class="quick-actions" id="quick-actions">
                        <div class="qa-title">어떤 도움이 필요하신가요?</div>
                        <div class="qa-grid">
                            <button class="qa-card" onclick="quickAction('전체 개념을 정리해줘')"><b>🗂 전체 개념 정리</b><span>단원 간 연결성 파악</span></button>
                            <button class="qa-card" onclick="quickAction('학습 계획을 세워줘')"><b>🎯 학습 계획 수립</b><span>맞춤 학습 로드맵</span></button>
                            <button class="qa-card" onclick="quickAction('종합 문제 풀이 내줘')"><b>❓ 종합 문제 풀이</b><span>통합적 사고 훈련</span></button>
                            <button class="qa-card" onclick="quickAction('단원 연결 분석해줘')"><b>🔗 단원 연결 분석</b><span>흐름과 맥락 이해</span></button>
                        </div>
                    </div>
                    <div id="chat-box"></div>
                    <div class="loading" id="loading">AI가 답변을 생성하고 있습니다...</div>
                    <div class="input-area">
                        <input type="text" id="user-input" placeholder="메시지를 입력하세요..." />
                        <button class="send-btn" id="send-btn">전송</button>
                    </div>
                </div>

                <div class="tab-pane" id="pane-pdf" style="display:none">
                    <div class="pdf-ref-header">📄 참고 자료 (PDF)</div>
                    <div class="pdf-ref-hint">체크한 PDF를 근거로 답변합니다. (PDF 학습에 올린 자료)</div>
                    <div class="pdf-ref-list" id="pdf-ref-list"><div class="pdf-ref-empty">불러오는 중…</div></div>
                </div>

                <div class="tab-pane" id="pane-note" style="display:none">
                    <div class="note-head">📝 <span id="note-title">Overview Agent</span> 필기</div>
                    <textarea id="note-area" placeholder="여기에 필기를 작성하세요. 자동 저장됩니다."></textarea>
                    <div class="note-status" id="note-status">불러오는 중…</div>
                </div>
            </section>

            <!-- 우측: 학습 현황 -->
            <aside class="status-panel">
                <div class="panel-head">📊 학습 현황</div>
                <div class="status-ring-row">
                    <div class="prog-ring" id="prog-ring">
                        <div class="prog-ring-inner"><b id="prog-pct">--%</b><small>전체 진도율</small></div>
                    </div>
                    <div class="ring-legend">
                        <div><i class="ldot done"></i> 완료 <b id="cnt-done">-</b></div>
                        <div><i class="ldot prog"></i> 진행중 <b id="cnt-prog">-</b></div>
                        <div><i class="ldot wait"></i> 대기 <b id="cnt-wait">-</b></div>
                    </div>
                </div>
                <div class="status-tabs">
                    <button class="stab active" data-stab="units" onclick="switchStatusTab('units')">전체 단원</button>
                    <button class="stab" data-stab="history" onclick="switchStatusTab('history')">학습 기록</button>
                </div>
                <div class="status-scroll">
                    <div id="status-units"><div class="agent-empty">불러오는 중…</div></div>
                    <div id="status-history" style="display:none"><div class="agent-empty">불러오는 중…</div></div>
                </div>
                <button class="status-more" onclick="location.href='/history-view'">전체 진도 상세 보기 →</button>
            </aside>
        </div>

        <script>
            /*__TOPBAR_SCRIPT__*/

            // ── 전역 변수 ──────────────────────────────────────
            var debugLogs = [];
            var quizHistory = [];
            var currentQuizTopic = '';
            var accessToken = null;
            var currentUserEmail = null;
            // 튜터가 참조할 PDF id 목록 (사이드바 체크박스, localStorage 유지)
            var selectedPdfIds = [];
            try {
                var _savedPdfIds = localStorage.getItem("bdi_selected_pdf_ids");
                if (_savedPdfIds) selectedPdfIds = JSON.parse(_savedPdfIds) || [];
            } catch (e) { selectedPdfIds = []; }
            // PDF 참조 모드(기본 OFF) / 개발자 모드(기본 OFF) — 토글로 패널 노출
            var pdfMode = false, devMode = false;
            try { pdfMode = localStorage.getItem("bdi_pdf_mode") === "1"; } catch (e) {}
            try { devMode = localStorage.getItem("bdi_dev_mode") === "1"; } catch (e) {}

            // 좌측 패널(PDF/개발자) 노출 제어 — 둘 다 OFF면 2단(채팅+단원), 하나라도 ON이면 3단
            function applyPanelVisibility() {
                var left = document.querySelector(".debug-sidebar");
                var pdfSec = document.getElementById("pdf-section");
                var devPanel = document.getElementById("dev-panel");
                if (pdfSec) pdfSec.style.display = pdfMode ? "flex" : "none";
                if (devPanel) {
                    devPanel.style.display = devMode ? "block" : "none";
                    if (devMode) devPanel.classList.remove("collapsed");
                }
                if (left) left.style.display = (pdfMode || devMode) ? "flex" : "none";
            }
            function initToggles() {
                var pt = document.getElementById("pdf-toggle");
                var dt = document.getElementById("dev-toggle");
                if (pt) {
                    pt.checked = pdfMode;
                    pt.addEventListener("change", function () {
                        pdfMode = pt.checked;
                        try { localStorage.setItem("bdi_pdf_mode", pdfMode ? "1" : "0"); } catch (e) {}
                        applyPanelVisibility();
                        if (pdfMode) loadPdfList();
                    });
                }
                if (dt) {
                    dt.checked = devMode;
                    dt.addEventListener("change", function () {
                        devMode = dt.checked;
                        try { localStorage.setItem("bdi_dev_mode", devMode ? "1" : "0"); } catch (e) {}
                        applyPanelVisibility();
                    });
                }
                applyPanelVisibility();
            }

            // ── 페이지 전환 ────────────────────────────────────
            function showApp(skipWelcome) {
                // 신규 학습자 게이트: 진단 미완료면 진단 페이지로 이동
                if (accessToken) {
                    fetch("/api/diagnostic/status", { headers: { "Authorization": "Bearer " + accessToken } })
                        .then(function(r){ return r.json(); })
                        .then(function(st){ if (st && st.has_diagnostic === false) { location.href = "/diagnostic"; } })
                        .catch(function(){});
                }
                document.getElementById("login-page").style.display = "none";
                document.getElementById("app-container").style.display = "flex";
                var emailEl = document.getElementById("logged-user-email");
                if (emailEl) emailEl.textContent = currentUserEmail || "";
                // 로그인 시 관리자 네비게이션 링크 노출
                var adminLinks = document.querySelectorAll(".admin-link");
                for (var i = 0; i < adminLinks.length; i++) {
                    adminLinks[i].style.display = accessToken ? "inline-block" : "none";
                }
                applyPanelVisibility();
                loadPdfList();
                loadUnitOverview();
                if (!skipWelcome) {
                    generateWelcomeMessage();
                }
            }

            // ── 참고 자료(PDF) 사이드바 ─────────────────────────
            function loadPdfList() {
                var listEl = document.getElementById("pdf-ref-list");
                if (!listEl || !accessToken) return;
                fetch("/api/pdf/list", {
                    headers: { "Authorization": "Bearer " + accessToken }
                })
                .then(function(res) { return res.json(); })
                .then(function(data) {
                    var items = (data && data.items) || [];
                    if (items.length === 0) {
                        listEl.innerHTML = '<div class="pdf-ref-empty">올린 PDF가 없습니다.<br>PDF 학습에서 먼저 업로드하세요.</div>';
                        return;
                    }
                    // 삭제된 PDF는 선택 목록에서 제거
                    var validIds = items.map(function(it) { return it.pdf_id; });
                    selectedPdfIds = selectedPdfIds.filter(function(id) { return validIds.indexOf(id) !== -1; });
                    savePdfSelection();

                    listEl.innerHTML = "";
                    items.forEach(function(it) {
                        var checked = selectedPdfIds.indexOf(it.pdf_id) !== -1;
                        var row = document.createElement("label");
                        row.className = "pdf-ref-item" + (checked ? " checked" : "");
                        var title = it.title || it.filename || "(제목 없음)";
                        var pages = it.pages ? (it.pages + "p") : "";
                        row.innerHTML =
                            '<input type="checkbox" ' + (checked ? "checked" : "") + ' value="' + it.pdf_id + '">' +
                            '<span><span class="pdf-ref-title"></span>' +
                            (pages ? '<span class="pdf-ref-meta">' + pages + '</span>' : '') + '</span>';
                        // 제목은 textContent로 안전하게 주입 (XSS 방지)
                        row.querySelector(".pdf-ref-title").textContent = title;
                        var cb = row.querySelector("input");
                        cb.addEventListener("change", function() {
                            togglePdfRef(it.pdf_id, cb.checked, row);
                        });
                        listEl.appendChild(row);
                    });
                })
                .catch(function() {
                    listEl.innerHTML = '<div class="pdf-ref-empty">PDF 목록을 불러오지 못했습니다.</div>';
                });
            }

            function togglePdfRef(pdfId, checked, rowEl) {
                var idx = selectedPdfIds.indexOf(pdfId);
                if (checked && idx === -1) selectedPdfIds.push(pdfId);
                if (!checked && idx !== -1) selectedPdfIds.splice(idx, 1);
                if (rowEl) rowEl.classList.toggle("checked", checked);
                savePdfSelection();
            }

            function savePdfSelection() {
                try { localStorage.setItem("bdi_selected_pdf_ids", JSON.stringify(selectedPdfIds)); } catch (e) {}
            }

            function generateWelcomeMessage() {
                var progressData = null;

                fetch("/progress", {
                    headers: { "Authorization": "Bearer " + accessToken }
                })
                .then(function(res) {
                    // 토큰 만료 → 로그인 화면으로(이유 표시)
                    if (isAuthExpired(res)) return Promise.reject("401");
                    return res.json();
                })
                .then(function(data) {
                    progressData = data;
                    // 수준 배지 및 분석 패널 업데이트
                    if (data.user_level) { updateLevelBadge(data.user_level); }
                    updateAssessmentFromProgress(data);
                    // 대화 이력 로드
                    return fetch("/history", {
                        headers: { "Authorization": "Bearer " + accessToken }
                    }).then(function(res) { return res.json(); });
                })
                .then(function(histData) {
                    var chatBox = document.getElementById("chat-box");
                    if (!chatBox) return;
                    chatBox.innerHTML = "";

                    var messages = (histData && histData.messages) || [];

                    // 이전 대화 이력 렌더링
                    if (messages.length > 0) {
                        var sepDiv = document.createElement("div");
                        sepDiv.className = "message bot history-separator";
                        sepDiv.textContent = "── 이전 대화 기록 ──";
                        chatBox.appendChild(sepDiv);

                        messages.forEach(function(msg) {
                            var userDiv = document.createElement("div");
                            userDiv.className = "message user";
                            userDiv.textContent = msg.question;
                            chatBox.appendChild(userDiv);

                            var botDiv = document.createElement("div");
                            botDiv.className = "message bot";
                            if (window.marked) {
                                var rawHTML = marked.parse(msg.answer);
                                botDiv.innerHTML = window.DOMPurify ? DOMPurify.sanitize(rawHTML) : rawHTML;
                            } else {
                                botDiv.textContent = msg.answer;
                            }
                            chatBox.appendChild(botDiv);
                        });

                        var endDiv = document.createElement("div");
                        endDiv.className = "message bot history-separator";
                        endDiv.textContent = "── 새 대화 시작 ──";
                        chatBox.appendChild(endDiv);
                    }

                    // 환영/현황 메시지
                    var result = buildWelcomeContent(progressData);
                    var msgDiv = document.createElement("div");
                    msgDiv.className = "message bot";
                    msgDiv.style.whiteSpace = "pre-wrap";
                    msgDiv.textContent = result.text;
                    chatBox.appendChild(msgDiv);

                    renderSuggestions(result.suggestions, chatBox);
                    chatBox.scrollTop = chatBox.scrollHeight;
                    // 세션 진입 직후 AI 선제 발화 (약점·목표 기반)
                    fireProactiveOpener();
                })
                .catch(function(err) {
                    if (err === "401") return;
                    // /progress 실패 시 최소한 환영 메시지라도 표시
                    var chatBox = document.getElementById("chat-box");
                    if (!chatBox) return;
                    chatBox.innerHTML = "";
                    var msgDiv = document.createElement("div");
                    msgDiv.className = "message bot";
                    msgDiv.textContent = (currentUserEmail || "") + "님, 환영합니다! 질문을 입력해주세요.";
                    chatBox.appendChild(msgDiv);
                    fireProactiveOpener();
                });
            }

            function updateAssessmentFromProgress(data) {
                var setEl = function(id, val) {
                    var el = document.getElementById(id);
                    if (el) el.innerHTML = val;
                };
                var lvl = data.user_level || {};
                if (lvl.level) {
                    setEl("assess-level",
                        "<span class='level-badge " + lvl.level + "'>" +
                        lvl.emoji + " " + lvl.label + " (" + lvl.description + ")</span>");
                    var barEl = document.getElementById("assess-level-bar");
                    if (barEl) barEl.style.width = (lvl.score || 0) + "%";
                    setEl("assess-level-score", (lvl.score || 0) + "점");
                }
                var units = data.units || [];
                var weakUids = data.weak_units || [];
                if (weakUids.length > 0) {
                    var weakHtml = weakUids.map(function(uid) {
                        var u = units.find(function(x) { return x.unit_id === uid; });
                        return "<span class='assessment-tag weak'>" + (u ? u.unit_name : uid) + "</span>";
                    }).join(" ");
                    setEl("assess-weak", weakHtml);
                } else {
                    setEl("assess-weak", "<span style='color:#999'>없음</span>");
                }
                setEl("assess-intention", "<span style='color:#999'>--</span>");
                setEl("assess-unit", "<span style='color:#999'>--</span>");
                setEl("assess-saved", "<span style='color:#999'>--</span>");
            }

            function buildWelcomeContent(data) {
                var units    = data.units      || [];
                var weakUnits= data.weak_units || [];
                var nextId   = data.next_recommended || null;
                var lvl      = (data.user_level || {}).level || "beginner";
                var unitNames = {
                    "1": "선사시대와 국가의 형성", "2": "고대 국가의 발전",
                    "3": "고려의 성립과 변천",    "4": "조선의 성립과 발전",
                    "5": "국제 질서의 변동과 근대 국가 수립 운동",
                    "6": "일제 강점과 민족 운동의 전개", "7": "대한민국의 발전"
                };

                var studied = units.filter(function(u) {
                    return u.study_count > 0 || u.quiz_count > 0;
                });

                // ── 신규 사용자 ──────────────────────────────────
                if (studied.length === 0) {
                    var newSugg = [
                        { text: "🚀 1단원부터 차근차근", action: "1단원 핵심 개념 쉽게 알려줘" },
                        { text: "📋 전체 단원 목차 보기",  action: "단원 목차 보여줘" },
                        { text: "✏️ 내 실력 먼저 확인",   action: "현재 실력 테스트 해줘" }
                    ];
                    return {
                        text: currentUserEmail + "님, 환영합니다! 🎓\n\n"
                            + "한국사능력검정시험은 총 7개 단원으로 구성되어 있습니다.\n"
                            + "어디서부터 시작할까요?",
                        suggestions: newSugg
                    };
                }

                // ── 복귀 사용자 ──────────────────────────────────
                var masteryLabel = {
                    "excellent": "⭐⭐⭐ 우수", "good": "⭐⭐ 양호",
                    "fair": "⭐ 보통", "weak": "⚠️ 취약", "unknown": "❓ 미평가"
                };

                var lines = [];
                lines.push(currentUserEmail + "님, 다시 오셨군요! 👋");
                lines.push("");
                lines.push("📊 학습 현황 (" + studied.length + "/7단원):");
                studied.forEach(function(u) {
                    var label = masteryLabel[u.mastery_level] || "❓";
                    var quizInfo = u.quiz_count > 0
                        ? " (퀴즈 " + u.correct_count + "/" + u.quiz_count + "정답)"
                        : " (퀴즈 미응시)";
                    lines.push("  " + u.unit_id + "단원 " + u.unit_name + ": " + label + quizInfo);
                });
                if (weakUnits.length > 0) {
                    lines.push("\n⚠️ 취약 단원: " + weakUnits.map(function(uid) {
                        return uid + "단원 " + (unitNames[uid] || uid);
                    }).join(", "));
                }
                if (nextId) {
                    lines.push("\n💡 오늘의 추천: " + nextId + "단원 [" + (unitNames[nextId] || nextId) + "]");
                }

                // ── 수준별 복귀 제안 칩 ────────────────────────
                var suggestions = [];
                if (weakUnits.length > 0) {
                    var wuid = weakUnits[0];
                    if (lvl === "beginner") {
                        suggestions.push({ text: "⚠️ " + wuid + "단원 기초 복습", action: wuid + "단원 기초 개념부터 알려줘" });
                    } else {
                        suggestions.push({ text: "⚠️ " + wuid + "단원 집중 복습", action: wuid + "단원 핵심 내용 정리해줘" });
                    }
                }
                if (nextId) {
                    if (lvl === "advanced") {
                        suggestions.push({ text: "🎯 " + nextId + "단원 실전 문제", action: nextId + "단원 실전 수준 문제 내줘" });
                    } else {
                        suggestions.push({ text: "🚀 " + nextId + "단원 계속하기", action: nextId + "단원 알려줘" });
                    }
                    suggestions.push({ text: "📝 " + nextId + "단원 퀴즈", action: nextId + "단원 퀴즈 내줘" });
                }
                if (lvl === "advanced") {
                    suggestions.push({ text: "📊 전 단원 비교 정리", action: "7개 단원 핵심 비교 정리해줘" });
                } else {
                    suggestions.push({ text: "📋 전체 단원 목차", action: "단원 목차 보여줘" });
                }

                return { text: lines.join("\n"), suggestions: suggestions.slice(0, 4) };
            }

            function escapeHtml(text) {
                return text
                    .replace(/&/g, "&amp;")
                    .replace(/</g, "&lt;")
                    .replace(/>/g, "&gt;");
            }

            function showLoginPage() {
                document.getElementById("login-page").style.display = "flex";
                document.getElementById("app-container").style.display = "none";
                // 채팅 초기화
                var chatBox = document.getElementById("chat-box");
                if (chatBox) { chatBox.innerHTML = ""; }
                quizHistory = [];
                currentQuizTopic = '';
            }

            // 로그인 만료(401) — 토큰을 지우고 로그인 화면으로, 이유를 적어 준다. 서버는 이제 사용자를 토큰에서만
            // 가려서(예전엔 만료돼도 body 의 이메일을 믿었다 — 감사) 만료된 토큰이면 401 을 준다. 그걸 조용히
            // '(응답 없음)'으로 삼키지 않고 여기로 모은다.
            function handleAuthExpired() {
                try {
                    localStorage.removeItem("bdi_access_token");
                    localStorage.removeItem("bdi_user_email");
                } catch (e) {}
                accessToken = null;
                currentUserEmail = null;
                clearSilenceTimer();
                showLoginPage();
                var msgEl = document.getElementById("login-msg");
                if (msgEl) msgEl.textContent = "로그인이 만료되었습니다. 다시 로그인해 주세요.";
            }
            function isAuthExpired(res) {
                if (res && res.status === 401) { handleAuthExpired(); return true; }
                return false;
            }

            function switchTab(tab) {
                var loginSec = document.getElementById("login-form-section");
                var signupSec = document.getElementById("signup-form-section");
                var tabLogin = document.getElementById("tab-login-btn");
                var tabSignup = document.getElementById("tab-signup-btn");
                if (tab === "login") {
                    loginSec.style.display = "block";
                    signupSec.style.display = "none";
                    tabLogin.classList.add("active");
                    tabSignup.classList.remove("active");
                    document.getElementById("login-msg").textContent = "";
                } else {
                    loginSec.style.display = "none";
                    signupSec.style.display = "block";
                    tabLogin.classList.remove("active");
                    tabSignup.classList.add("active");
                    document.getElementById("signup-msg").textContent = "";
                }
            }

            // ── 로컬 스토리지 ──────────────────────────────────
            function saveAuthToStorage() {
                try {
                    if (accessToken && currentUserEmail) {
                        localStorage.setItem("bdi_access_token", accessToken);
                        localStorage.setItem("bdi_user_email", currentUserEmail);
                    } else {
                        localStorage.removeItem("bdi_access_token");
                        localStorage.removeItem("bdi_user_email");
                    }
                } catch (e) {}
            }

            function loadAuthFromStorage() {
                try {
                    accessToken = localStorage.getItem("bdi_access_token");
                    currentUserEmail = localStorage.getItem("bdi_user_email");
                } catch (e) {
                    accessToken = null;
                    currentUserEmail = null;
                }
            }

            // ── 로그인 전역 함수 (onclick에서 직접 호출) ──────
            function doLogin() {
                var email = document.getElementById("login-email").value.trim();
                var password = document.getElementById("login-password").value;
                var msgEl = document.getElementById("login-msg");
                var btn = document.getElementById("login-submit-btn");
                if (!email || !password) {
                    msgEl.textContent = "이메일과 비밀번호를 입력해주세요.";
                    return;
                }
                msgEl.textContent = "";
                btn.disabled = true;
                btn.textContent = "로그인 중...";
                fetch("/auth/login", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ email: email, password: password })
                })
                .then(function(res) { return res.json(); })
                .then(function(data) {
                    btn.disabled = false;
                    btn.textContent = "로그인";
                    if (data.access_token) {
                        accessToken = data.access_token;
                        currentUserEmail = data.email;
                        saveAuthToStorage();
                        window.location.href = "/home";
                    } else {
                        msgEl.textContent = data.detail || "로그인에 실패했습니다.";
                    }
                })
                .catch(function() {
                    btn.disabled = false;
                    btn.textContent = "로그인";
                    msgEl.textContent = "서버 오류가 발생했습니다.";
                });
            }

            function doSignup() {
                var email = document.getElementById("signup-email").value.trim();
                var password = document.getElementById("signup-password").value;
                var msgEl = document.getElementById("signup-msg");
                var btn = document.getElementById("signup-submit-btn");
                if (!email || !password) {
                    msgEl.textContent = "이메일과 비밀번호를 입력해주세요.";
                    return;
                }
                if (password.length < 4) {
                    msgEl.textContent = "비밀번호는 4자 이상이어야 합니다.";
                    return;
                }
                msgEl.textContent = "";
                btn.disabled = true;
                btn.textContent = "가입 중...";
                fetch("/auth/signup", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ email: email, password: password })
                })
                .then(function(res) { return res.json(); })
                .then(function(data) {
                    btn.disabled = false;
                    btn.textContent = "회원가입";
                    if (data.access_token) {
                        accessToken = data.access_token;
                        currentUserEmail = data.email;
                        saveAuthToStorage();
                        window.location.href = "/home";
                    } else {
                        msgEl.textContent = data.detail || "회원가입에 실패했습니다.";
                    }
                })
                .catch(function() {
                    btn.disabled = false;
                    btn.textContent = "회원가입";
                    msgEl.textContent = "서버 오류가 발생했습니다.";
                });
            }
            
            // 디버그 로그 함수들
            function startDebugging() {
                debugLogs = [];
                var debugLog = document.getElementById("debug-log");
                if (debugLog) {
                    debugLog.textContent = "디버깅 시작...\n";
                }
            }
            
            function addDebugLog(message) {
                var debugLog = document.getElementById("debug-log");
                if (!debugLog) return;
                
                var timestamp = new Date().toLocaleTimeString();
                var logEntry = "[" + timestamp + "] " + message;
                debugLogs.push(logEntry);
                debugLog.textContent = debugLogs.join("\n");
                debugLog.scrollTop = debugLog.scrollHeight;
            }
            
            // 제안 칩 전부 제거
            function clearSuggestions() {
                document.querySelectorAll(".suggestion-chips").forEach(function(el) { el.remove(); });
            }

            // 제안 칩 렌더링
            function renderSuggestions(suggestions, chatBox) {
                if (!suggestions || suggestions.length === 0) return;
                var wrap = document.createElement("div");
                wrap.className = "suggestion-chips";
                suggestions.forEach(function(s) {
                    var btn = document.createElement("button");
                    btn.className = "suggestion-chip";
                    btn.textContent = s.text;
                    btn.addEventListener("click", function() {
                        clearSuggestions();
                        sendMessageText(s.action);
                    });
                    wrap.appendChild(btn);
                });
                chatBox.appendChild(wrap);
                chatBox.scrollTop = chatBox.scrollHeight;
            }

            // 텍스트를 직접 input에 넣고 전송
            function sendMessageText(text) {
                var userInput = document.getElementById("user-input");
                if (userInput) {
                    userInput.value = text;
                    sendMessage();
                }
            }

            // 메시지 추가 함수
            function addMessage(text, type, suggestions) {
                var chatBox = document.getElementById("chat-box");
                if (!chatBox) return;

                var messageDiv = document.createElement("div");
                messageDiv.className = "message " + type;

                // ⭐ markdown 렌더링
                if (type === "bot" && window.marked) {
                    var rawHTML = marked.parse(text);
                    messageDiv.innerHTML = window.DOMPurify ? DOMPurify.sanitize(rawHTML) : rawHTML;
                } else {
                    messageDiv.textContent = text;
                }

                chatBox.appendChild(messageDiv);

                // 봇 응답 뒤에 제안 칩 렌더링
                if (type === "bot") {
                    renderSuggestions(suggestions, chatBox);
                }

                chatBox.scrollTop = chatBox.scrollHeight;
                return messageDiv;
            }

            // ── AI 선제 발화: 침묵 넛지(약 25초) + 세션 진입 발화 ──
            var SILENCE_MS = 25000;
            var silenceTimer = null, silenceIdx = 0, silenceCount = 0;
            var silenceNudges = [
                "어디서 막히는지 알려줄래? 같이 풀어보자.",
                "방금 내용 중 헷갈리는 부분 있어?",
                "다른 각도로 다시 설명해줄까?",
                "원하면 관련 퀴즈로 점검해볼까? '퀴즈 내줘'라고 해봐."
            ];
            function clearSilenceTimer() { if (silenceTimer) { clearTimeout(silenceTimer); silenceTimer = null; } }
            function scheduleSilence() {
                if (!accessToken) return;
                silenceTimer = setTimeout(fireSilenceNudge, SILENCE_MS);
            }
            function bumpSilenceTimer() { clearSilenceTimer(); silenceCount = 0; scheduleSilence(); }
            function fireSilenceNudge() {
                silenceTimer = null;
                var appEl = document.getElementById("app-container");
                if (!appEl || appEl.style.display === "none" || document.hidden) return;
                var sendBtnEl = document.getElementById("send-btn");
                if (sendBtnEl && sendBtnEl.disabled) return;  // 응답 대기 중이면 보류
                addMessage(silenceNudges[silenceIdx % silenceNudges.length], "bot");
                silenceIdx++; silenceCount++;
                if (silenceCount < 2) scheduleSilence();  // 최대 2회까지만 부드럽게 넛지
            }

            // 세션 진입 직후 선제 발화 (약점·목표 기반, LLM)
            function fireProactiveOpener() {
                if (!accessToken) return;
                fetch("/api/proactive/opener", { headers: { "Authorization": "Bearer " + accessToken } })
                  .then(function(r){ if (isAuthExpired(r)) return null; return r.json(); })
                  .then(function(d){
                      if (!accessToken) return;   // 만료로 로그인 화면이 됐다
                      if (d && d.message) {
                          var sug = [];
                          if (d.suggested_unit) {
                              sug = [{ text: "📝 " + d.suggested_unit + "단원 퀴즈", action: d.suggested_unit + "단원 퀴즈 내줘" },
                                     { text: "📖 " + d.suggested_unit + "단원 설명", action: d.suggested_unit + "단원 알려줘" }];
                          }
                          addMessage(d.message, "bot", sug);
                      }
                      bumpSilenceTimer();
                  })
                  .catch(function(){ bumpSilenceTimer(); });
            }

            // ── 우측 단원 네비게이션 ────────────────────────────
            var activeUnitId = null;        // 현재 포커스 단원, null=overview
            var currentAgent = "overview";  // 'overview' 또는 '1'~'7'
            function escapeUnit(s){ return (s==null?'':String(s)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
            var UNIT_DESC = {1:"선사시대의 전개와 국가 형성 과정",2:"고대 국가의 성장과 문화 발전",3:"고려의 건국과 통치 체제",4:"조선의 건국과 통치 체제",5:"근대 국제 질서와 개화 운동",6:"일제 강점기 민족 운동",7:"현대 대한민국의 성장과 발전"};
            var UNIT_ICON = {1:"🏛",2:"🏯",3:"📜",4:"⚖",5:"🌐",6:"✊",7:"🇰🇷"};
            window.__unitNames = {};

            function loadUnitOverview() {
                if (!accessToken) return;
                fetch("/api/units/overview", { headers: { "Authorization": "Bearer " + accessToken } })
                  .then(function(r){ if (isAuthExpired(r)) return null; return r.json(); })
                  .then(function(d){ if (d) { renderAgents(d); renderStatus(d); } })
                  .catch(function(){});
            }
            function _statusOf(pct, has) {
                if (!has || pct <= 0) return { k:"wait", t:"대기" };
                if (pct >= 80) return { k:"done", t:"완료" };
                return { k:"prog", t:"학습중" };
            }
            // 좌측: 단원별 전문 Agent
            function renderAgents(d) {
                var el = document.getElementById("agent-list"); if (!el) return;
                var units = (d && d.units) || [];
                if (!units.length) { el.innerHTML = '<div class="agent-empty">단원 정보 없음</div>'; return; }
                el.innerHTML = "";
                units.forEach(function(u){
                    var id = u.unit_id;
                    window.__unitNames[id] = u.unit_name;
                    var row = document.createElement("div");
                    row.className = "agent-row" + (String(id) === String(activeUnitId) ? " active" : "");
                    row.setAttribute("data-agent", id);
                    row.innerHTML =
                        '<div class="ai">' + (UNIT_ICON[id] || "📘") + '</div>' +
                        '<div class="am"><div class="an">' + id + '. ' + escapeUnit(u.unit_name) + '</div>' +
                        '<div class="ad">' + (UNIT_DESC[id] || "") + '</div></div>' +
                        '<div class="ao"></div>';
                    row.addEventListener("click", function(){ selectAgent(String(id), row); });
                    el.appendChild(row);
                });
            }
            // 우측: 학습 현황(진도율 링 + 카운트 + 단원별 상태)
            function renderStatus(d) {
                var units = (d && d.units) || [];
                var el = document.getElementById("status-units"); if (!el) return;
                var done=0, prog=0, wait=0, sum=0;
                var rows = "";
                units.forEach(function(u){
                    window.__unitNames[u.unit_id] = u.unit_name;
                    var pct = Math.max(0, Math.min(100, Math.round(u.progress || 0)));
                    var has = (u.weakness && u.weakness !== "미측정");
                    var s = _statusOf(pct, has);
                    if (s.k === "done") done++; else if (s.k === "prog") prog++; else wait++;
                    sum += pct;
                    rows +=
                        '<div class="unit-stat" style="cursor:pointer" onclick="location.href=\'/unit/' + u.unit_id + '\'"><div class="unit-stat-top">' +
                        '<span class="unit-stat-name">' + u.unit_id + '. ' + escapeUnit(u.unit_name) + '</span>' +
                        '<span class="unit-stat-badge ' + s.k + '">' + s.t + '</span></div>' +
                        '<div class="unit-stat-meta">숙련도 ' + pct + '%' + (u.last_studied ? ' · ' + u.last_studied : '') + '</div>' +
                        '<div class="unit-stat-bar"><span style="width:' + pct + '%"></span></div></div>';
                });
                el.innerHTML = rows || '<div class="agent-empty">단원 정보 없음</div>';
                var overall = Math.round(sum / (units.length || 1));
                var pe = document.getElementById("prog-pct"); if (pe) pe.textContent = overall + "%";
                var ring = document.getElementById("prog-ring");
                if (ring) ring.style.background = "conic-gradient(#6366f1 " + overall + "%, #e8ecf3 " + overall + "%)";
                var cd=document.getElementById("cnt-done"), cp=document.getElementById("cnt-prog"), cw=document.getElementById("cnt-wait");
                if (cd) cd.textContent = done; if (cp) cp.textContent = prog; if (cw) cw.textContent = wait;
            }

            // 에이전트 선택(= 단원 포커스 / overview)
            function selectAgent(key, el) {
                currentAgent = key;
                document.querySelectorAll(".agent-card, .agent-row").forEach(function(c){
                    c.classList.toggle("active", c.getAttribute("data-agent") === key);
                });
                var t=document.getElementById("ag-title"), sub=document.getElementById("ag-sub"), nt=document.getElementById("note-title");
                var uname = window.__unitNames[key] || "";
                if (key === "overview") {
                    activeUnitId = null;
                    if (t) t.textContent = "안녕하세요! 저는 Overview Agent입니다.";
                    if (sub) sub.textContent = "전체 단원을 연결하여 학습 목표 달성을 도와드릴게요.";
                    if (nt) nt.textContent = "Overview Agent";
                } else {
                    if (t) t.textContent = key + "단원 " + uname + " 전문 Agent예요.";
                    if (sub) sub.textContent = "이 단원에 집중해 설명·퀴즈로 도와드릴게요.";
                    if (nt) nt.textContent = key + "단원 " + uname;
                    focusUnit(parseInt(key, 10));   // 백엔드 포커스 + 진입 메시지
                }
                loadNote(key);
            }

            var lastFocusMsg = null, focusReqId = 0;
            function focusUnit(unitId) {
                if (!accessToken) return;
                activeUnitId = unitId;
                var myReq = ++focusReqId;
                clearSilenceTimer();
                var headers = { "Content-Type": "application/json", "Authorization": "Bearer " + accessToken };
                fetch("/api/unit/focus", { method:"POST", headers: headers, body: JSON.stringify({ unit_id: unitId }) })
                  .then(function(r){ if (isAuthExpired(r)) return null; return r.json(); })
                  .then(function(d){
                      if (myReq !== focusReqId || !accessToken) return;
                      if (d && d.message) {
                          clearSuggestions();
                          if (lastFocusMsg && lastFocusMsg.parentNode &&
                              lastFocusMsg === lastFocusMsg.parentNode.lastElementChild) {
                              lastFocusMsg.parentNode.removeChild(lastFocusMsg);
                          }
                          lastFocusMsg = addMessage(d.message, "bot",
                              [{ text: "📝 " + unitId + "단원 퀴즈", action: unitId + "단원 퀴즈 내줘" },
                               { text: "📖 핵심 설명", action: unitId + "단원 핵심 설명해줘" }]);
                      }
                      bumpSilenceTimer();
                  })
                  .catch(function(){ bumpSilenceTimer(); });
            }

            // 중앙/우측 탭 + 퀵액션
            function switchChatTab(tab) {
                ["chat","pdf","note"].forEach(function(t){
                    var pane=document.getElementById("pane-"+t); if (pane) pane.style.display = (t===tab)?"flex":"none";
                });
                document.querySelectorAll(".ctab").forEach(function(b){ b.classList.toggle("active", b.getAttribute("data-tab")===tab); });
                if (tab==="pdf") loadPdfList();
                if (tab==="note") loadNote(currentAgent);
            }
            function switchStatusTab(stab) {
                document.querySelectorAll(".stab").forEach(function(b){ b.classList.toggle("active", b.getAttribute("data-stab")===stab); });
                var u=document.getElementById("status-units"), h=document.getElementById("status-history");
                if (u) u.style.display = (stab==="units")?"block":"none";
                if (h) h.style.display = (stab==="history")?"block":"none";
                if (stab==="history") loadHistory();
            }
            function quickAction(text){ sendMessageText(text); }

            function loadHistory() {
                var h=document.getElementById("status-history"); if (!h || !accessToken) return;
                fetch("/history", { headers:{ "Authorization":"Bearer "+accessToken } })
                  .then(function(r){ return r.json(); })
                  .then(function(d){
                      var msgs=(d&&d.messages)||[];
                      if (!msgs.length){ h.innerHTML='<div class="agent-empty">학습 기록이 없습니다.</div>'; return; }
                      h.innerHTML = msgs.slice(0,30).map(function(m){
                          return '<div class="hist-item"><div class="hq">'+escapeUnit((m.question||"").slice(0,40))+'</div>'+
                                 '<div class="ha">'+escapeUnit((m.answer||"").slice(0,50))+'</div></div>';
                      }).join("");
                  })
                  .catch(function(){ h.innerHTML='<div class="agent-empty">불러오기 실패</div>'; });
            }

            // 필기 모드(서버 저장)
            var noteTimer=null, noteLoadedKey=null;
            function loadNote(key) {
                var ta=document.getElementById("note-area"), st=document.getElementById("note-status");
                if (!ta || !accessToken) return;
                noteLoadedKey = key;
                if (st) st.textContent="불러오는 중…";
                fetch("/api/notes/"+encodeURIComponent(key), { headers:{ "Authorization":"Bearer "+accessToken } })
                  .then(function(r){ return r.json(); })
                  .then(function(d){ if (noteLoadedKey===key){ ta.value=(d&&d.content)||""; if(st) st.textContent="자동 저장됨"; } })
                  .catch(function(){ if(st) st.textContent="불러오기 실패"; });
            }
            function saveNoteSoon() {
                var ta=document.getElementById("note-area"), st=document.getElementById("note-status");
                if (!ta || !accessToken) return;
                if (st) st.textContent="저장 중…";
                if (noteTimer) clearTimeout(noteTimer);
                var key=currentAgent, val=ta.value;
                noteTimer=setTimeout(function(){
                    fetch("/api/notes/"+encodeURIComponent(key), { method:"POST",
                        headers:{ "Content-Type":"application/json","Authorization":"Bearer "+accessToken },
                        body: JSON.stringify({ content: val }) })
                      .then(function(){ if(st) st.textContent="자동 저장됨"; })
                      .catch(function(){ if(st) st.textContent="저장 실패"; });
                }, 700);
            }


            // 퀴즈 HTML 생성 함수
            // 퀴즈 글은 모델이 만든 것이다 — 사용자 입력·PDF 본문의 '<img onerror=…>' 를 되풀이하면 그대로 실행됐고,
            // 'A<B' 같은 글만 있어도 화면이 깨졌다(감사). 문제·선지·정답·속성값은 모두 이것을 거친다.
            function quizEsc(s) {
                return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
                    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
            }
            function createQuizHTML(quizContent, quizData, idx) {
                var question = '';
                var answer = '';
                var options = [];
                var correctAnswerNumber = 0;
                var quizType = 'objective'; // 기본값은 객관식
                
                // 구조화된 퀴즈 데이터가 있으면 사용
                if (quizData && quizData.success) {
                    question = quizData.question || '';
                    answer = quizData.answer || '';
                    options = quizData.options || [];
                    quizType = quizData.quiz_type || 'objective';
                    
                    // 객관식인 경우 정답 번호 추출 (한글 숫자 기호 지원)
                    if (quizType === 'objective') {
                        var answerMatch = answer.match(/^([①②③④⑤⑥⑦⑧⑨⑩]|\d+)/) || answer.match(/(\d+)\s*번/) || answer.match(/(\d+)\s*-/);
                        if (answerMatch) {
                            var answerSymbol = answerMatch[1];
                            // 한글 숫자 기호를 숫자로 변환
                            var symbolToNumber = {
                                '①': 1, '②': 2, '③': 3, '④': 4, '⑤': 5,
                                '⑥': 6, '⑦': 7, '⑧': 8, '⑨': 9, '⑩': 10
                            };
                            if (symbolToNumber[answerSymbol]) {
                                correctAnswerNumber = symbolToNumber[answerSymbol];
                            } else {
                                correctAnswerNumber = parseInt(answerSymbol);
                            }
                        }
                        console.log('정답 문자열:', answer, '추출된 번호:', correctAnswerNumber);
                    }
                } else {
                    // 기존 방식으로 파싱
                    var lines = quizContent.split('\\n');
                    
                    for (var i = 0; i < lines.length; i++) {
                        var line = lines[i].trim();
                        if (line.startsWith('문제:')) {
                            question = line.replace('문제:', '').trim();
                        } else if (line.startsWith('정답') || line.startsWith('모범답안')) {
                            answer = line.replace(/정답.*?:/, '').replace(/모범답안.*?:/, '').trim();
                            // 객관식인 경우 정답 번호 추출 (한글 숫자 기호 지원)
                            var answerMatch = answer.match(/^([①②③④⑤⑥⑦⑧⑨⑩]|\d+)/);
                            if (answerMatch) {
                                quizType = 'objective';
                                var answerSymbol = answerMatch[1];
                                // 한글 숫자 기호를 숫자로 변환
                                var symbolToNumber = {
                                    '①': 1, '②': 2, '③': 3, '④': 4, '⑤': 5,
                                    '⑥': 6, '⑦': 7, '⑧': 8, '⑨': 9, '⑩': 10
                                };
                                if (symbolToNumber[answerSymbol]) {
                                    correctAnswerNumber = symbolToNumber[answerSymbol];
                                } else {
                                    correctAnswerNumber = parseInt(answerSymbol);
                                }
                            } else {
                                quizType = 'subjective';
                            }
                        } else if (line.match(/^[①②③④⑤⑥⑦⑧⑨⑩]/)) {
                            options.push(line);
                            quizType = 'objective';
                        }
                    }
                }
                
                // reference 및 unit_id 정보 추출 (quizData에서)
                var reference = '';
                if (quizData && quizData.reference) {
                    reference = quizData.reference;
                }
                var unitId = (quizData && quizData.unit_id) ? quizData.unit_id : '';

                var quizHTML = '<div class="quiz-container" data-quiz-type="' + quizEsc(quizType) + '" data-unit-id="' + quizEsc(unitId) + '" data-correct-answer="' + quizEsc(correctAnswerNumber) + '" data-reference="' + (reference ? encodeURIComponent(reference) : '') + '">';
                quizHTML += '<div class="quiz-title">문제 ' + (idx || 1) + (quizType === 'subjective' ? ' (주관식)' : '') + '</div>';
                quizHTML += '<div class="quiz-question">' + quizEsc(question || '다음 중 올바른 답을 선택하세요.') + '</div>';
                
                if (quizType === 'subjective') {
                    // 주관식 문제 렌더링
                    quizHTML += '<div class="quiz-subjective-area">';
                    quizHTML += '<textarea class="quiz-subjective-input" placeholder="답을 작성해주세요..." rows="4"></textarea>';
                    quizHTML += '<button class="quiz-submit-btn" onclick="submitSubjectiveAnswer(this)">답안 제출</button>';
                    quizHTML += '</div>';
                } else {
                    // 객관식 문제 렌더링
                    // 기본 옵션 생성 (만약 파싱된 옵션이 없다면)
                    if (options.length === 0) {
                        options = [
                            '① 출력 기능',
                            '② 판단 기능', 
                            '③ 기억 기능',
                            '④ 연산 기능',
                            '⑤ 입력 기능'
                        ];
                        correctAnswerNumber = 1; // 기본 정답
                    }
                    
                    quizHTML += '<div class="quiz-options">';
                    
                    for (var j = 0; j < options.length; j++) {
                        var optionText = options[j].replace(/^[①②③④⑤⑥⑦⑧⑨⑩]\\s*/, '');
                        var optionNumber = j + 1;
                        quizHTML += '<div class="quiz-option" data-option="' + optionNumber + '" onclick="selectQuizOption(this)">';
                        quizHTML += '<div class="quiz-option-number">' + optionNumber + '</div>';
                        quizHTML += '<span>' + quizEsc(optionText) + '</span>';
                        quizHTML += '</div>';
                    }
                    
                    quizHTML += '</div>';
                }
                
                // 정답 표시 영역 (처음에는 숨김)
                quizHTML += '<div class="quiz-result" style="display: none;">';
                quizHTML += '<div class="quiz-feedback"></div>';
                quizHTML += '<div class="quiz-answer">';
                quizHTML += '<div class="quiz-answer-label">' + (quizType === 'subjective' ? '모범답안:' : '정답:') + '</div>';
                quizHTML += '<div class="quiz-answer-content">' + quizEsc(answer || '정답 정보가 없습니다.') + '</div>';
                quizHTML += '</div>';
                quizHTML += '</div>';
                
                quizHTML += '<button class="quiz-next-btn" onclick="nextQuiz()" style="display: none;">다음</button>';
                quizHTML += '</div>';
                
                return quizHTML;
            }
            
            // 퀴즈 메시지 추가 함수
            function addQuizMessage(quizContent, quizData, suggestions) {
                var chatBox = document.getElementById("chat-box");
                if (!chatBox) return;

                var messageDiv = document.createElement("div");
                messageDiv.className = "message bot quiz-msg";
                messageDiv.innerHTML = createQuizHTML(quizContent, quizData);
                chatBox.appendChild(messageDiv);
                renderSuggestions(suggestions, chatBox);
                chatBox.scrollTop = chatBox.scrollHeight;
            }

            // 여러 문제(3문제 세트)를 한 메시지에 순서대로 렌더
            function addQuizSet(list, assess, suggestions) {
                var chatBox = document.getElementById("chat-box");
                if (!chatBox) return;
                var unitId = (assess && assess.detected_unit && assess.detected_unit.unit_id) || "";
                var messageDiv = document.createElement("div");
                messageDiv.className = "message bot quiz-msg";
                var html = '<div class="quiz-set">';
                list.forEach(function (q, i) {
                    if (unitId && !q.unit_id) q.unit_id = unitId;
                    html += createQuizHTML("", q, i + 1);
                });
                html += '</div><div class="quiz-more-wrap">' +
                        '<button class="quiz-more-btn" onclick="generateNextQuiz()">＋ 더 풀기</button></div>';
                messageDiv.innerHTML = html;
                chatBox.appendChild(messageDiv);
                renderSuggestions(suggestions, chatBox);
                chatBox.scrollTop = chatBox.scrollHeight;
            }

            // 지도 메시지 추가 함수
            // 지도 메시지 추가 함수 (Google Maps iframe - 디버그용 추후 네이버 지도로 변경
            function addMapMessage(mapContent, mapData) {
                var chatBox = document.getElementById("chat-box");
                if (!chatBox) return;

                var messageDiv = document.createElement("div");
                messageDiv.className = "message bot";

                // 기본 위치: 강화도
                var lat = 37.7074;
                var lng = 126.4463;
                var label = "강화도";

                // mapData에 좌표가 있으면 사용
                if (mapData && mapData.lat && mapData.lng) {
                    lat = mapData.lat;
                    lng = mapData.lng;
                    label = mapData.location || label;
                }

                var iframe = document.createElement("iframe");
                iframe.src =
                    "https://www.google.com/maps?q=" +
                    lat + "," + lng +
                    "&z=11&output=embed";

                iframe.style.width = "100%";
                iframe.style.height = "300px";
                iframe.style.border = "0";
                iframe.style.borderRadius = "8px";

                messageDiv.appendChild(iframe);
                chatBox.appendChild(messageDiv);
                chatBox.scrollTop = chatBox.scrollHeight;
            }


            
            // 퀴즈 답안 선택 함수 (오답 3단계 에스컬레이션: 힌트→유도→설명)
            function selectQuizOption(selectedOption) {
                var quizContainer = selectedOption.closest('.quiz-container');
                if (quizContainer.getAttribute('data-locked') === '1') return;

                var correctNum = quizContainer.getAttribute('data-correct-answer') || '';
                var selectedNum = selectedOption.getAttribute('data-option');
                var allOptions = quizContainer.querySelectorAll('.quiz-option');
                var resultDiv = quizContainer.querySelector('.quiz-result');
                var feedbackDiv = quizContainer.querySelector('.quiz-feedback');
                var answerDiv = quizContainer.querySelector('.quiz-answer');
                var nextBtn = quizContainer.querySelector('.quiz-next-btn');
                var qEl = quizContainer.querySelector('.quiz-question');
                var question = qEl ? qEl.textContent : '';
                var unitId = quizContainer.getAttribute('data-unit-id') || '';
                var refEnc = quizContainer.getAttribute('data-reference') || '';
                var reference = refEnc ? decodeURIComponent(refEnc) : '';

                bumpSilenceTimer();
                allOptions.forEach(function(o){ o.classList.remove('selected'); o.style.pointerEvents = 'none'; });
                selectedOption.classList.add('selected');

                var headers = { 'Content-Type': 'application/json' };
                if (accessToken) headers['Authorization'] = 'Bearer ' + accessToken;
                var payload = { question: question, user_answer: selectedNum, model_answer: correctNum,
                                q_type: 'objective', unit_id: unitId || null,
                                reference: reference || null };

                fetch('/api/quiz/answer', { method: 'POST', headers: headers, body: JSON.stringify(payload) })
                  .then(function(r){ if (isAuthExpired(r)) return Promise.reject('401'); return r.json(); })
                  .then(function(d){
                      resultDiv.style.display = 'block';
                      feedbackDiv.innerHTML = '<div class="feedback-detail">' + quizEsc(d.message || '') + '</div>';
                      if (d.correct) {
                          selectedOption.classList.add('correct');
                          feedbackDiv.className = 'quiz-feedback correct';
                          if (answerDiv) answerDiv.style.display = 'none';
                          nextBtn.style.display = 'block';
                          quizContainer.setAttribute('data-locked', '1');
                          addDebugLog('객관식 정답');
                      } else if (d.can_retry) {
                          // 오답 1·2차 — 정답 비공개, 재선택 허용
                          selectedOption.classList.add('incorrect');
                          feedbackDiv.className = 'quiz-feedback incorrect';
                          if (answerDiv) answerDiv.style.display = 'none';
                          nextBtn.style.display = 'none';
                          addDebugLog('객관식 오답 ' + d.attempt + '차 (' + d.stage + ') — 다시 시도');
                          setTimeout(function(){
                              allOptions.forEach(function(o){ o.style.pointerEvents = 'auto'; o.classList.remove('incorrect','selected'); });
                          }, 1400);
                      } else {
                          // 3차 — 직접 설명 + 정답 공개
                          selectedOption.classList.add('incorrect');
                          feedbackDiv.className = 'quiz-feedback incorrect';
                          var co = quizContainer.querySelector('[data-option="' + correctNum + '"]');
                          if (co) co.classList.add('correct');
                          if (answerDiv) answerDiv.style.display = 'block';
                          nextBtn.style.display = 'block';
                          quizContainer.setAttribute('data-locked', '1');
                          addDebugLog('객관식 3차 — 정답 공개');
                      }
                      var cb = document.getElementById('chat-box'); if (cb) cb.scrollTop = cb.scrollHeight;
                  })
                  .catch(function(e){
                      if (e === '401') return;   // 로그인 화면으로 갔다 — 채점 결과를 지어내지 않는다
                      resultDiv.style.display = 'block';
                      var ok = String(selectedNum) === String(correctNum);
                      selectedOption.classList.add(ok ? 'correct' : 'incorrect');
                      feedbackDiv.innerHTML = ok ? '✅ 정답!' : '❌ 다시 생각해봐.';
                      feedbackDiv.className = 'quiz-feedback ' + (ok ? 'correct' : 'incorrect');
                      nextBtn.style.display = 'block';
                      quizContainer.setAttribute('data-locked', '1');
                  });
            }
            
            // 주관식 답안 제출 함수
            function submitSubjectiveAnswer(button) {
                var quizContainer = button.closest('.quiz-container');
                if (quizContainer.getAttribute('data-locked') === '1') return;
                var textarea = quizContainer.querySelector('.quiz-subjective-input');
                var userAnswer = textarea ? textarea.value.trim() : '';
                var resultDiv = quizContainer.querySelector('.quiz-result');
                var feedbackDiv = quizContainer.querySelector('.quiz-feedback');
                var answerDiv = quizContainer.querySelector('.quiz-answer');
                var nextBtn = quizContainer.querySelector('.quiz-next-btn');
                var answerContent = quizContainer.querySelector('.quiz-answer-content');
                var qEl = quizContainer.querySelector('.quiz-question');
                var question = qEl ? qEl.textContent : '';
                var modelAnswer = answerContent ? answerContent.textContent : '';
                var refEnc = quizContainer.getAttribute('data-reference') || '';
                var reference = refEnc ? decodeURIComponent(refEnc) : '';
                var unitId = quizContainer.getAttribute('data-unit-id') || '';

                if (!userAnswer) { alert('답을 작성해주세요.'); return; }
                bumpSilenceTimer();
                button.disabled = true; textarea.disabled = true; button.textContent = '채점 중...';

                var headers = { "Content-Type": "application/json" };
                if (accessToken) headers["Authorization"] = "Bearer " + accessToken;
                var payload = { question: question, user_answer: userAnswer, model_answer: modelAnswer,
                                q_type: 'subjective', unit_id: unitId || null,
                                reference: reference || null };

                fetch("/api/quiz/answer", { method: "POST", headers: headers, body: JSON.stringify(payload) })
                .then(function(response) { if (isAuthExpired(response)) return Promise.reject("401"); return response.json(); })
                .then(function(d) {
                    resultDiv.style.display = 'block';
                    feedbackDiv.innerHTML = '<div class="feedback-detail">' + quizEsc(d.message || '') + '</div>';
                    if (d.correct) {
                        feedbackDiv.className = 'quiz-feedback correct';
                        if (answerDiv) answerDiv.style.display = 'block';
                        nextBtn.style.display = 'block';
                        quizContainer.setAttribute('data-locked', '1');
                        button.textContent = '답안 제출';
                        addDebugLog('주관식 정답');
                    } else if (d.can_retry) {
                        // 오답 1·2차 — 모범답안 비공개, 재시도 허용
                        feedbackDiv.className = 'quiz-feedback incorrect';
                        if (answerDiv) answerDiv.style.display = 'none';
                        nextBtn.style.display = 'none';
                        textarea.disabled = false; button.disabled = false;
                        button.textContent = '다시 제출 (' + d.attempt + '/3)';
                        try { textarea.focus(); } catch (e) {}
                        addDebugLog('주관식 오답 ' + d.attempt + '차 (' + d.stage + ') — 다시 시도');
                    } else {
                        // 3차 — 직접 설명 + 모범답안 공개
                        feedbackDiv.className = 'quiz-feedback incorrect';
                        if (answerDiv) answerDiv.style.display = 'block';
                        nextBtn.style.display = 'block';
                        quizContainer.setAttribute('data-locked', '1');
                        button.textContent = '답안 제출';
                        addDebugLog('주관식 3차 — 모범답안 공개');
                    }
                    var cb = document.getElementById('chat-box'); if (cb) cb.scrollTop = cb.scrollHeight;
                })
                .catch(function(error) {
                    if (error === "401") return;   // 로그인 화면으로 갔다
                    resultDiv.style.display = 'block'; nextBtn.style.display = 'block';
                    feedbackDiv.innerHTML = '<div class="feedback-submitted">답안이 제출되었습니다.</div>';
                    feedbackDiv.className = 'quiz-feedback';
                    if (answerDiv) answerDiv.style.display = 'block';
                    textarea.disabled = false; button.disabled = false; button.textContent = '답안 제출';
                    quizContainer.setAttribute('data-locked', '1');
                    addDebugLog('주관식 채점 네트워크 오류: ' + error.message);
                });
            }
            
            // 다음 퀴즈 함수
            function nextQuiz() {
                console.log('다음 퀴즈 요청됨');
                addDebugLog('다음 퀴즈 생성 요청');
                
                // 현재 퀴즈를 히스토리에 추가
                var currentQuiz = document.querySelector('.quiz-container');
                if (currentQuiz) {
                    var question = currentQuiz.querySelector('.quiz-question').textContent;
                    quizHistory.push(question);
                    console.log('퀴즈 히스토리에 추가:', question);
                    addDebugLog('퀴즈 히스토리 업데이트: ' + quizHistory.length + '개 문제');
                }
                
                // 새로운 퀴즈 생성 요청
                generateNextQuiz();
            }
            
            // 다음 퀴즈 생성 함수
            function generateNextQuiz() {
                addDebugLog('새로운 퀴즈 생성 중...');
                
                // 히스토리 정보를 포함한 요청 메시지 생성
                var historyInfo = '';
                if (quizHistory.length > 0) {
                    historyInfo = ' (이미 나온 문제들: ' + quizHistory.slice(-3).join(', ') + ')';
                }
                
                var nextQuizRequest = '다음 문제를 만들어주세요' + historyInfo;
                if (currentQuizTopic) {
                    nextQuizRequest = currentQuizTopic + '에 대한 ' + nextQuizRequest;
                }
                
                console.log('퀴즈 요청 메시지:', nextQuizRequest);
                addDebugLog('퀴즈 요청: ' + nextQuizRequest);
                
                // 서버에 요청
                var headers = { "Content-Type": "application/json" };
                if (accessToken) {
                    headers["Authorization"] = "Bearer " + accessToken;
                }
                fetch("/ask", {
                    method: "POST",
                    headers: headers,
                    // 사용자는 서버가 토큰에서만 가린다 — body 에 이메일을 싣지 않는다.
                    body: JSON.stringify({
                        text: nextQuizRequest,
                        selected_pdf_ids: (pdfMode ? selectedPdfIds : [])
                    })
                })
                .then(function(response) {
                    if (isAuthExpired(response)) return Promise.reject("401");
                    return response.json();
                })
                .then(function(data) {
                    if (data.success) {
                        var bdi = data.data || {};
                        var botMessage = data.data["final_answer"] || "새로운 문제를 생성했습니다.";
                        var suggestions = data.data["suggestions"] || [];

                        if (bdi.result && bdi.result.type === "quiz") {
                            var assess = bdi.bdi_assessment || {};
                            var quizList = bdi.result.quiz_list || [];
                            if (quizList.length > 1) {
                                addQuizSet(quizList, assess, suggestions);
                            } else {
                                var quizData = bdi.result.quiz_data || quizList[0] || {};
                                // 문항에 이미 단원이 있으면(종합 퀴즈의 문항별 단원) 덮지 않는다
                                if (!quizData.unit_id && assess.detected_unit && assess.detected_unit.unit_id) {
                                    quizData.unit_id = assess.detected_unit.unit_id;
                                }
                                addQuizMessage(botMessage, quizData, suggestions);
                            }
                            addDebugLog("새로운 퀴즈 생성 완료");
                        } else {
                            addMessage(botMessage, "bot", suggestions);
                            addDebugLog("일반 답변: " + botMessage);
                        }
                    } else {
                        addMessage("퀴즈 생성 중 오류가 발생했습니다: " + data.error, "error");
                        addDebugLog("퀴즈 생성 오류: " + data.error);
                    }
                })
                .catch(function(error) {
                    if (error === "401") return;   // 로그인 화면으로 갔다
                    addMessage("네트워크 오류가 발생했습니다.", "error");
                    addDebugLog("네트워크 오류: " + error.message);
                });
            }
            
            // 상단 수준 배지 업데이트
            function updateLevelBadge(lvl) {
                var badgeEl = document.getElementById("user-level-badge");
                if (!badgeEl || !lvl || !lvl.level) return;
                badgeEl.innerHTML = "<span class='level-badge " + lvl.level + "' style='opacity:0.9'>" +
                    lvl.emoji + " " + lvl.label + "</span>";
            }

            // 전송 함수
            // 전송 중 UI 잠금/해제 (로딩 표시 + 중복 전송 방지)
            function setSending(sending) {
                var loading = document.getElementById("loading");
                var sendBtn = document.getElementById("send-btn");
                var input = document.getElementById("user-input");
                if (loading) loading.style.display = sending ? "block" : "none";
                if (sendBtn) sendBtn.disabled = sending;
                if (input) {
                    input.disabled = sending;
                    input.placeholder = sending ? "답변을 생성하는 중입니다…" : "메시지를 입력하세요...";
                }
                if (!sending && input) input.focus();
            }

            function sendMessage() {
                console.log("sendMessage 함수 호출됨");

                // 전송 중이면 중복 전송 방지
                var sendBtnEl = document.getElementById("send-btn");
                if (sendBtnEl && sendBtnEl.disabled) {
                    console.log("이미 전송 중 - 중복 요청 무시");
                    return;
                }

                // 이전 제안 칩 제거
                clearSuggestions();
                clearSilenceTimer();  // 사용자 활동 — 침묵 넛지 보류

                startDebugging();
                addDebugLog("sendMessage 함수 호출됨");

                var userInput = document.getElementById("user-input");
                if (!userInput) {
                    console.error("userInput 요소를 찾을 수 없습니다!");
                    addDebugLog("userInput 요소를 찾을 수 없습니다!");
                    return;
                }

                var message = userInput.value.trim();
                console.log("입력된 메시지:", message);
                addDebugLog("입력된 메시지: " + message);

                if (!message) {
                    console.log("메시지가 비어있습니다.");
                    addDebugLog("메시지가 비어있습니다.");
                    return;
                }
                
                console.log("sendMessage 처리 시작:", message);
                addDebugLog("메시지 처리 시작");

                // 사용자 메시지 표시
                addMessage(message, "user");
                userInput.value = "";
                
                // 서버 요청
                addDebugLog("서버 요청 전송 중...");
                var t0 = Date.now();
                setSending(true);

                var headers = { "Content-Type": "application/json" };
                if (accessToken) {
                    headers["Authorization"] = "Bearer " + accessToken;
                }
                fetch("/ask", {
                    method: "POST",
                    headers: headers,
                    body: JSON.stringify({
                        text: message,
                        selected_pdf_ids: (pdfMode ? selectedPdfIds : [])
                    })
                })
                .then(function(response) {
                    if (isAuthExpired(response)) return Promise.reject("401");
                    return response.json();
                })
                .then(function(data) {
                    var elapsed = Date.now() - t0;
                    addDebugLog("처리 시간: " + elapsed + "ms");
                    
                    if (data.success) {
                        var bdi = data.data || {};

                        // ── 학습 분석 패널 업데이트 ──────────────────────────────
                        var assess = bdi.bdi_assessment || {};
                        var setEl = function(id, val) {
                            var el = document.getElementById(id);
                            if (el) el.innerHTML = val;
                        };

                        // 수준 배지
                        var lvl = assess.user_level || {};
                        if (lvl.level) {
                            setEl("assess-level",
                                "<span class='level-badge " + lvl.level + "'>" +
                                lvl.emoji + " " + lvl.label + " (" + lvl.description + ")</span>");
                            var barEl = document.getElementById("assess-level-bar");
                            if (barEl) barEl.style.width = (lvl.score || 0) + "%";
                            setEl("assess-level-score", (lvl.score || 0) + "점");
                            // 상단 사용자 바 배지도 업데이트
                            updateLevelBadge(lvl);
                        }

                        // 의도
                        var intentionLabels = {
                            "qa": "💬 질문·답변 (QA)", "quiz": "📝 퀴즈 요청",
                            "guidance": "🗺️ 학습 가이드", "map": "🗺️ 지도",
                            "incorrect": "❌ 교육과정 외", "unknown": "❓ 미분류"
                        };
                        setEl("assess-intention", intentionLabels[assess.intention] || assess.intention || "-");
                        // 감지된 단원
                        if (assess.detected_unit && assess.detected_unit.unit_id) {
                            setEl("assess-unit", "<span class='assessment-tag ok'>" +
                                assess.detected_unit.unit_id + "단원 " + assess.detected_unit.unit_name + "</span>");
                        } else {
                            setEl("assess-unit", "<span style='color:#999'>감지 안됨</span>");
                        }
                        // DB 저장
                        setEl("assess-saved", assess.unit_saved ? "✅ 저장됨" : "⬜ 미저장 (비로그인 또는 단원 미감지)");
                        // 취약 단원
                        if (assess.weak_units && assess.weak_units.length > 0) {
                            var weakHtml = assess.weak_units.map(function(n){ return "<span class='assessment-tag weak'>" + n + "</span>"; }).join(" ");
                            setEl("assess-weak", weakHtml);
                        } else {
                            setEl("assess-weak", "<span style='color:#999'>없음</span>");
                        }
                        // 추천 단원
                        if (assess.next_recommended) {
                            setEl("assess-next", "<span class='assessment-tag'>" + assess.next_recommended + "단원</span>");
                        } else {
                            setEl("assess-next", "<span style='color:#999'>없음</span>");
                        }
                        // ─────────────────────────────────────────────────────────

                        // BDI 플로우 정보 표시
                        addDebugLog("=== BDI 플로우 결과 ===");
                        if (bdi.intention) {
                            addDebugLog("의도 분류: " + bdi.intention);
                        }
                        if (bdi.refined_input) {
                            addDebugLog("정제된 입력: " + bdi.refined_input);
                        }
                        
                        // NEO Query RAG 정보 표시
                        if (bdi.neo_query || bdi.neo_execution) {
                            addDebugLog("=== NEO Query RAG 정보 ===");
                        }
                        if (bdi.neo_query) {
                            addDebugLog("NEO Query 변환: " + bdi.neo_query);
                        }
                        if (bdi.neo_predicates && bdi.neo_predicates.length > 0) {
                            addDebugLog("사용된 predicate: " + bdi.neo_predicates.join(", "));
                        }
                        if (bdi.neo_execution && bdi.neo_execution.success) {
                            addDebugLog("NEO Query 실행 성공: " + bdi.neo_execution.results.length + "개 매칭된 사실");
                            if (bdi.neo_execution.results && bdi.neo_execution.results.length > 0) {
                                addDebugLog("매칭된 사실들:");
                                for (var i = 0; i < Math.min(bdi.neo_execution.results.length, 5); i++) {
                                    var result = bdi.neo_execution.results[i];
                                    addDebugLog("  - " + result.fact_string);
                                }
                                if (bdi.neo_execution.results.length > 5) {
                                    addDebugLog("  ... 및 " + (bdi.neo_execution.results.length - 5) + "개 더");
                                }
                            }
                        }
                        if (bdi.neo_relevant_facts && bdi.neo_relevant_facts.length > 0) {
                            addDebugLog("관련 사실들 (" + bdi.neo_relevant_facts.length + "개):");
                            for (var i = 0; i < Math.min(bdi.neo_relevant_facts.length, 3); i++) {
                                addDebugLog("  - " + bdi.neo_relevant_facts[i]);
                            }
                            if (bdi.neo_relevant_facts.length > 3) {
                                addDebugLog("  ... 및 " + (bdi.neo_relevant_facts.length - 3) + "개 더");
                            }
                        }
                        
                        // 결과 정보 표시
                        addDebugLog("=== 최종 결과 ===");
                        if (bdi.result) {
                            addDebugLog("결과 타입: " + bdi.result.type);
                            if (bdi.result.query) {
                                addDebugLog("KQML 쿼리: " + bdi.result.query);
                            }
                            if (bdi.result.goal) {
                                addDebugLog("설정된 목표: " + bdi.result.goal);
                            }
                            if (bdi.result.plan && bdi.result.plan.length > 0) {
                                addDebugLog("생성된 계획 (" + bdi.result.plan.length + "단계):");
                                for (var i = 0; i < Math.min(bdi.result.plan.length, 3); i++) {
                                    addDebugLog("  " + (i+1) + ". " + bdi.result.plan[i]);
                                }
                                if (bdi.result.plan.length > 3) {
                                    addDebugLog("  ... 및 " + (bdi.result.plan.length - 3) + "단계 더");
                                }
                            }
                        }
                        
                        var botMessage = data.data["final_answer"] || "답변을 생성했습니다.";
                        var suggestions = data.data["suggestions"] || [];

                        // 퀴즈 타입인지 확인
                        if (bdi.result && bdi.result.type === "quiz") {
                            var quizData = bdi.result.quiz_data || {};
                            var quizAssess = bdi.bdi_assessment || {};
                            // 문항에 이미 단원이 있으면(종합 퀴즈의 문항별 단원) 덮지 않는다
                            if (!quizData.unit_id && quizAssess.detected_unit && quizAssess.detected_unit.unit_id) {
                                quizData.unit_id = quizAssess.detected_unit.unit_id;
                            }

                            // 퀴즈 주제 추적 (첫 번째 퀴즈인 경우)
                            // 사용자가 새로 청한 퀴즈마다 그 말로 주제를 다시 잡는다('다음' 버튼은 이 길을 안 지난다) —
                            // 첫 퀴즈 때 한 번만 정하면 '다음' 한 번에 굳어 나중의 다른 단원 요청에도 옛 주제가 붙었다.
                            var _sentText = String(message || '').trim();
                            if (_sentText) {
                                // 보낸 글에서 — 입력 칸은 보낼 때 이미 비워서 거기서 읽으면 늘 빈 주제였다(감사).
                                var inputValue = _sentText;
                                if (inputValue) {
                                    currentQuizTopic = inputValue.replace(/퀴즈|문제|내\s*줘|만들어|생성|해\s*줘|하나|좀/g, ' ')
                                        .replace(/\s+/g, ' ').trim();
                                    if (currentQuizTopic) {
                                        addDebugLog("퀴즈 주제 설정: " + currentQuizTopic);
                                    }
                                }
                            }

                            var quizList = bdi.result.quiz_list || [];
                            if (quizList.length > 1) {
                                addQuizSet(quizList, quizAssess, suggestions);
                                addDebugLog("퀴즈 세트 렌더링: " + quizList.length + "문제");
                            } else {
                                addQuizMessage(botMessage, quizData, suggestions);
                                addDebugLog("퀴즈 렌더링: " + botMessage);
                            }
                        } else if (bdi.result && bdi.result.type === "map") {
                            addMapMessage(botMessage, bdi.result);
                            addDebugLog("지도 렌더링: " + (bdi.result.location || "위치 정보 없음"));
                        } else {
                            addMessage(botMessage, "bot", suggestions);
                            addDebugLog("최종 답변: " + botMessage);
                        }
                    } else {
                        // 에러 응답에도 bdi_assessment 표시
                        var errAssess = (data.data || {}).bdi_assessment || {};
                        var intentionLabels2 = {
                            "incorrect": "❌ 교육과정 외", "unknown": "❓ 미분류",
                            "guidance": "🗺️ 학습 가이드"
                        };
                        var setEl2 = function(id, val) { var el = document.getElementById(id); if (el) el.innerHTML = val; };
                        if (errAssess.intention) {
                            setEl2("assess-intention", intentionLabels2[errAssess.intention] || errAssess.intention);
                        }
                        setEl2("assess-unit", "<span style='color:#999'>감지 안됨</span>");
                        setEl2("assess-saved", "⬜ 미저장");
                        setEl2("assess-weak", "<span style='color:#999'>-</span>");
                        setEl2("assess-next", "<span style='color:#999'>-</span>");
                        var errSuggestions = (data.data || {}).suggestions || [
                            { text: "🚀 1단원부터 시작", action: "1단원 알려줘" },
                            { text: "📋 단원 목차 보기", action: "단원 목차 보여줘" }
                        ];
                        addMessage("오류: " + data.error, "bot", errSuggestions);
                        addDebugLog("서버 오류: " + data.error);
                    }
                })
                .catch(function(error) {
                    if (error === "401") return;   // 로그인 화면으로 갔다(이유는 로그인 칸에)
                    addMessage("네트워크 오류가 발생했습니다.", "error");
                    var errorMsg = error && error.message ? error.message : error;
                    addDebugLog("네트워크 오류: " + errorMsg);
                })
                .finally(function() {
                    setSending(false);  // 성공·실패 모두 잠금 해제
                    bumpSilenceTimer(); // 응답 후 침묵 타이머 재시작
                    loadUnitOverview(); // 단원 진행도 갱신
                });
            }

            // DOM 로드 완료 후 초기화
            document.addEventListener("DOMContentLoaded", function() {
                console.log("DOM 로드 완료");
                initToggles();  // PDF 참조 / 개발자 모드 토글 초기화
                
                // 입력 필드 이벤트 리스너
                var userInput = document.getElementById("user-input");
                if (userInput) {
                    userInput.addEventListener("keypress", function(e) {
                        if (e.key === "Enter") {
                            console.log("Enter 키 감지");
                            sendMessage();
                        }
                    });
                    // 입력 중에는 침묵 넛지 보류
                    userInput.addEventListener("input", function() { clearSilenceTimer(); });
                }
                // 필기 자동 저장
                var noteArea = document.getElementById("note-area");
                if (noteArea) noteArea.addEventListener("input", saveNoteSoon);

                // 전송 버튼 이벤트 리스너
                var sendBtn = document.getElementById("send-btn");
                if (sendBtn) {
                    sendBtn.addEventListener("click", function(e) {
                        console.log("전송 버튼 클릭");
                        e.preventDefault();
                        sendMessage();
                    });
                }

                // 개발자 보기(디버그) 패널 접기/펼치기
                var devToggle = document.getElementById("dev-panel-toggle");
                if (devToggle) {
                    devToggle.addEventListener("click", function() {
                        var panel = document.getElementById("dev-panel");
                        if (panel) panel.classList.toggle("collapsed");
                    });
                }

                // Enter 키로 로그인/회원가입
                ["login-email", "login-password"].forEach(function(id) {
                    var el = document.getElementById(id);
                    if (el) el.addEventListener("keypress", function(e) {
                        if (e.key === "Enter") doLogin();
                    });
                });
                ["signup-email", "signup-password"].forEach(function(id) {
                    var el = document.getElementById(id);
                    if (el) el.addEventListener("keypress", function(e) {
                        if (e.key === "Enter") doSignup();
                    });
                });

                // ── 로그아웃 버튼 ──────────────────────────────
                var logoutBtn = document.getElementById("logout-btn");
                if (logoutBtn) {
                    logoutBtn.addEventListener("click", function() {
                        if (accessToken) {
                            fetch("/auth/logout", {
                                method: "POST",
                                headers: { "Authorization": "Bearer " + accessToken }
                            }).catch(function() {});
                        }
                        accessToken = null;
                        currentUserEmail = null;
                        saveAuthToStorage();
                        showLoginPage();
                    });
                }

                // ── 초기 상태: 저장된 토큰 확인 ───────────────
                loadAuthFromStorage();
                if (accessToken && currentUserEmail) {
                    showApp(); // 재방문 시에도 학습 현황 로드
                } else {
                    showLoginPage();
                    // 다른 화면(단원 집중 모드 등)에서 만료로 넘어왔으면 이유를 보여 준다
                    if (/[?&]expired=1/.test(location.search)) {
                        var expMsg = document.getElementById("login-msg");
                        if (expMsg) expMsg.textContent = "로그인이 만료되었습니다. 다시 로그인해 주세요.";
                    }
                }

                // 디버그 로그 초기화
                var debugLog = document.getElementById("debug-log");
                if (debugLog) {
                    debugLog.textContent = "디버그 로그가 여기에 표시됩니다...\n";
                }

                console.log("초기화 완료");
            });
        </script>
    </body>
    </html>
    """)

if __name__ == "__main__":
    main()