"""main/features/health_store.py — 운동·식단·체성분·수면/물 기록 저장소.

**이 파일은 `main/bdi/store.py` 를 모범으로 삼되 한 가지가 다르다.**

`bdi/store.py` 는 `PRAGMA user_version` 으로 스키마 버전을 관리하는데, **그 값은 DB 파일당
정수 하나뿐이고 `IntentionStore` 가 이미 1 로 소비했다.** 여기서 같은 게이트를 복사하면
`cur >= SCHEMA_VERSION` 이 참이라 **DDL 이 한 번도 실행되지 않는다 — 그것도 조용히.**
그래서 같은 DB 를 쓰는 다른 스키마 소유자들의 방식을 따른다:
`CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` 로 컬럼 존재를 관측한 뒤 `ALTER`
(`conversation_state_tracker._initialize_database` 선례).

**표를 하나로 두는 이유.** 화면이 '날짜별 일지'라 기본 질의가 "그날 전부" 다 —
`WHERE day = ?` 한 번이면 끝난다. 종류마다 표를 나누면 매 조회가 4연타가 되고, 나중에
삼성헬스가 새 종류를 들고 올 때마다 DDL 을 또 고쳐야 한다. 집계에 쓰는 수치만 실컬럼으로
빼고(`amount`/`kcal`) 종류별 나머지는 `detail` JSON 에 넣는다.

**`source`/`ext_id` 는 지금 아무도 안 쓴다.** 삼성헬스 가져오기가 붙을 자리를 미리 판 것이다 —
`(source, ext_id)` 부분 유니크 인덱스가 같은 내보내기 파일을 두 번 읽어도 중복이 안 생기게
한다. 나중에 스키마를 바꾸지 않고 `import_rows()` 에 호출부만 붙이면 된다.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["HealthStore", "KINDS"]

# 기록 종류. 화면의 서브폼과 1:1 이고, 삼성헬스 가져오기도 이 값으로 매핑한다.
KINDS = ("exercise", "meal", "body", "sleep", "water")

# 종류별 `amount` 의 단위와 **있을 법한 범위**. 범위 밖은 저장하지 않는다.
#   왜 필요한가: 손가락이 미끄러져 체중 724 kg 이 들어가면 추세 그래프가 통째로 납작해지고,
#   그걸 지우기 전까지 화면이 거짓말을 한다. 숫자 하나가 나머지 전부를 못 쓰게 만든다.
#   상한은 넉넉하게 잡는다 — 막는 것은 오타지 특이한 사람이 아니다.
LIMITS = {
    "exercise": ("분", 1, 1440),        # 하루를 넘길 수 없다
    "meal":     ("인분", 0.1, 20),
    "body":     ("kg", 20, 400),
    "sleep":    ("시간", 0, 24),
    "water":    ("L", 0, 20),
}
KCAL_MAX = 20000                        # 한 건 기준. 이걸 넘으면 자릿수 오타다


def range_error(kind: str, amount) -> Optional[str]:
    """수치가 그 종류의 범위 밖이면 사람이 읽을 사유. 괜찮으면 None. add·update 가 같은 규칙을 쓴다."""
    lo_hi = LIMITS.get(kind)
    if amount is None or not lo_hi or lo_hi[1] <= amount <= lo_hi[2]:
        return None
    return "%s 값 %s 이(가) 범위(%s~%s %s) 밖입니다" % (kind, amount, lo_hi[1], lo_hi[2], lo_hi[0])

# ── 목표 ────────────────────────────────────────────────────────────────────
# **방향이 항목마다 다르다.** 이걸 뭉개면 같은 진행바가 정반대를 뜻하게 된다 —
# 섭취 120% 는 나쁜 소식이고 운동 120% 는 좋은 소식이다. 화면이 그걸 구분해서
# 칠하고 말하려면 방향을 데이터로 들고 있어야 한다.
#   at_most  — 넘지 않는 게 목표(섭취 칼로리)
#   at_least — 채우는 게 목표(운동·물·수면·소모)
#   target   — 가까워지는 게 목표(체중)
GOALS = {
    "kcal_in":       ("at_most",  "하루 섭취", "kcal", 500, 8000),
    "kcal_burn":     ("at_least", "하루 소모", "kcal", 50, 5000),
    "exercise_min":  ("at_least", "하루 운동", "분", 5, 600),
    "exercise_days": ("at_least", "주 운동 일수", "일", 1, 7),
    "water":         ("at_least", "하루 물", "L", 0.5, 10),
    "sleep":         ("at_least", "하루 수면", "시간", 3, 14),
    "weight":        ("target",   "목표 체중", "kg", 20, 400),
}

# 문자열 길이 상한 — 코드로 강제한다. BDI 에서 LLM 출력 전문이 그대로 들어가
# 네 곳에 중복 저장된 실측 사고가 있었다(store.py STATUS_REASON_MAX 주석 참조).
TITLE_MAX = 120
NOTE_MAX = 500
DETAIL_MAX = 2000

# 갱신 허용 컬럼. **모델·렌더러가 준 dict 를 그대로 흘리지 않는다** —
# 여기가 열려 있으면 `kind`/`source`/`created_at` 까지 바꿔 집계를 조용히 망가뜨릴 수 있다.
UPDATABLE = ("day", "at", "title", "amount", "unit", "kcal", "estimated", "detail", "note")

# 가져오기가 받아들이는 칸. 파서가 준 dict 를 `**kwargs` 로 펴면 예상 밖 키 하나에
# `TypeError` 가 나고 임포트 전체가 죽는다 — 그래서 여기서 걸러 이름만 보고한다.
# `source` 가 없는 건 일부러다: 출처는 호출자가 인자로 주고 행이 못 사칭하게 한다.
_IMPORT_KEYS = ("kind", "day", "at", "title", "amount", "unit", "kcal",
                "estimated", "detail", "note", "ext_id")

_DDL = """
CREATE TABLE IF NOT EXISTS health_entries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    day        TEXT NOT NULL,
    at         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    amount     REAL,
    unit       TEXT,
    kcal       INTEGER,
    estimated  INTEGER NOT NULL DEFAULT 0,
    detail     TEXT,
    note       TEXT,
    source     TEXT NOT NULL DEFAULT 'manual',
    ext_id     TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_health_day ON health_entries(day, kind);

CREATE UNIQUE INDEX IF NOT EXISTS idx_health_ext
    ON health_entries(source, ext_id) WHERE ext_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS health_goals (
    key        TEXT PRIMARY KEY,
    value      REAL NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# `executescript()` 로 돌리면 안 된다 — 그 메서드는 대기 중인 트랜잭션을 **암묵 COMMIT**
# 한 뒤 스크립트를 실행해서, BEGIN IMMEDIATE 로 연 마이그레이션 트랜잭션이 DDL 직전에
# 끊긴다. 한 문씩 execute 한다(bdi/store.py 와 같은 이유).
_DDL_STATEMENTS = [s.strip() for s in _DDL.split(";") if s.strip()]


def _now() -> str:
    return datetime.now().isoformat()


def today_key() -> str:
    """일지의 축이 되는 로컬 날짜 키. 렌더러의 `todayKey()`(panels.js)와 같은 형식."""
    return datetime.now().strftime("%Y-%m-%d")


def _clip(v, limit: int) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s[:limit] if s else ""


def _num(v) -> Optional[float]:
    """숫자만 통과. 빈 문자열·None·쓰레기는 전부 None 이다.

    **0 과 '모름' 을 구분하려고** None 을 살린다 — 체중을 안 적은 날과 0kg 인 날은 다르다.
    """
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None      # NaN/Inf 배제


class HealthStore:
    """`health_entries` 한 표의 유일한 소유자.

    자기 연결을 쓴다. `ConversationStateTracker` 의 연결을 빌리지 않는 이유는 그쪽이
    **하나의 연결을 여러 스레드가 공유**하는 형태라, 여기서 `BEGIN IMMEDIATE` 를 걸면
    남의 스레드가 쓰던 트랜잭션에 얹혀 버리기 때문이다(bdi/store.py 와 같은 판단).
    """

    def __init__(self, db_path: str, *, wal: bool = True, timeout: float = 10.0):
        self.db_path = Path(db_path)
        # 렌더러 요청 스레드와 도구 호출 스레드가 함께 쓴다.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False,
                                     timeout=timeout, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        # 재진입 가능해야 한다 — add() 안에서 다시 _tx() 를 여는 경로가 생길 수 있다.
        self._lock = threading.RLock()
        self.wal_enabled = False
        self._conn.execute("PRAGMA busy_timeout = %d" % int(timeout * 1000))
        if wal:
            self._enable_wal()

    # ── 연결·트랜잭션 ────────────────────────────────────────────────────────
    def _enable_wal(self) -> None:
        """WAL 은 **DB 파일에 눌러붙는 설정**이라 같은 파일을 쓰는 다른 소비자에게도
        적용된다. 이미 켜져 있을 가능성이 높고, 못 켜도 그냥 포기한다(busy_timeout 만으로)."""
        try:
            mode = self._conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            self.wal_enabled = str(mode).lower() == "wal"
        except Exception as e:
            logger.warning("health: WAL 전환 예외(무시): %s", e)

    @contextmanager
    def _tx(self):
        """`BEGIN IMMEDIATE` ~ `COMMIT`. 중첩되면 바깥 트랜잭션에 합류한다.

        `with self._conn:` 을 쓰지 않는다 — 그건 정상 종료 시 `commit()` 을 호출해
        바깥 트랜잭션까지 끊는다.
        """
        with self._lock:
            nested = self._conn.in_transaction
            if not nested:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                if not nested:
                    try:
                        self._conn.execute("ROLLBACK")
                    except Exception:
                        pass
                raise
            else:
                if not nested:
                    try:
                        self._conn.execute("COMMIT")
                    except BaseException:
                        # COMMIT 이 실패하면(디스크 가득참 등) 이 자리는 except 절을 안 탄다.
                        # 여기서 되돌리지 않으면 **트랜잭션이 열린 채로 남아** 다음 쓰기가
                        # 남의 미완료 트랜잭션에 합류하고, 읽기는 커밋되지 않은 행을 본다.
                        try:
                            self._conn.execute("ROLLBACK")
                        except Exception:
                            pass
                        raise

    def _q(self, sql: str, params=()) -> List[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    # ── 스키마 ───────────────────────────────────────────────────────────────
    def migrate(self) -> bool:
        """표·인덱스를 만들고, 나중에 컬럼이 늘면 관측해서 붙인다.

        **`PRAGMA user_version` 을 쓰지 않는다** — 파일 머리말 참조. 대신 컬럼 존재를
        직접 보고 없는 것만 `ALTER` 한다. 이 방식은 버전 숫자를 공유하지 않으므로
        같은 DB 에 소유자가 여럿이어도 서로를 막지 않는다.

        반환: **성공했는가**(바뀐 게 있는가가 아니다). `IF NOT EXISTS` 는 표를 만들었는지
        아닌지를 알려주지 않으므로 '변경 여부'를 정직하게 셀 수 없다 — 그걸 반환하면
        첫 기동에 표를 만들고도 False 가 나와 호출부가 오해한다.
        """
        try:
            with self._tx() as conn:
                for stmt in _DDL_STATEMENTS:
                    conn.execute(stmt)
                # 앞으로 컬럼이 늘면 여기에 (이름, DDL 조각) 을 추가한다.
                # CREATE TABLE IF NOT EXISTS 는 기존 표의 스키마를 바꾸지 않으므로
                # ALTER 가 따로 필요하다.
                wanted: Dict[str, str] = {}
                have = {r["name"] for r in conn.execute("PRAGMA table_info(health_entries)")}
                for col, ddl in wanted.items():
                    if col not in have:
                        conn.execute("ALTER TABLE health_entries ADD COLUMN %s" % ddl)
                        logger.info("health 스키마: 컬럼 %s 추가", col)
            n = self._q("SELECT COUNT(*) c FROM health_entries")[0]["c"]
            logger.info("health 스키마 준비 완료 (기록 %d건, WAL=%s)", n, self.wal_enabled)
            return True
        except Exception as e:
            logger.error("health 마이그레이션 실패: %s", e, exc_info=True)
            return False

    # ── 쓰기 ─────────────────────────────────────────────────────────────────
    def add(self, kind: str, *, day: Optional[str] = None, at: Optional[str] = None,
            title: str = "", amount=None, unit: Optional[str] = None, kcal=None,
            estimated: bool = False, detail: Optional[Any] = None,
            note: Optional[str] = None, source: str = "manual",
            ext_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """기록 한 건. 실패하면 None — 예외를 밖으로 내지 않는다."""
        kind = str(kind or "").strip()
        if kind not in KINDS:
            logger.warning("health.add: 알 수 없는 종류 %r", kind)
            return None
        now = _now()
        day = _clip(day, 10) or today_key()
        at = _clip(at, 40) or now
        # 범위 밖 수치는 저장하지 않는다. 한 건의 오타가 추세 그래프를 통째로 망친다.
        amount = _num(amount)
        lo_hi = LIMITS.get(kind)
        if amount is not None and lo_hi and not (lo_hi[1] <= amount <= lo_hi[2]):
            logger.warning("health.add: %s 의 값 %s 이(가) 범위(%s~%s) 밖 — 저장하지 않음",
                           kind, amount, lo_hi[1], lo_hi[2])
            return None
        kcal_n = _num(kcal)
        if kcal_n is not None and not (0 <= kcal_n <= KCAL_MAX):
            kcal_n = None                 # 칼로리만 버린다 — 기록 자체는 남길 가치가 있다
        if isinstance(detail, (dict, list)):
            try:
                detail = json.dumps(detail, ensure_ascii=False)
            except Exception:
                detail = None
        try:
            with self._tx() as conn:
                cur = conn.execute(
                    "INSERT INTO health_entries(day, at, kind, title, amount, unit, kcal,"
                    " estimated, detail, note, source, ext_id, created_at, updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (day, at, kind, _clip(title, TITLE_MAX) or "", amount,
                     _clip(unit, 12) or (lo_hi[0] if lo_hi else None),
                     int(kcal_n) if kcal_n is not None else None,
                     1 if estimated else 0, _clip(detail, DETAIL_MAX),
                     _clip(note, NOTE_MAX), _clip(source, 20) or "manual",
                     _clip(ext_id, 120) or None, now, now))
                rid = cur.lastrowid
            return self.get(rid)
        except sqlite3.IntegrityError:
            # (source, ext_id) 중복 = 같은 외부 기록을 다시 가져왔다. 오류가 아니다.
            logger.info("health.add: 이미 가져온 외부 기록 (source=%s ext_id=%s)", source, ext_id)
            return None
        except Exception as e:
            logger.error("health.add 실패: %s", e, exc_info=True)
            return None

    def update(self, entry_id: int, **fields) -> bool:
        """`UPDATABLE` 에 있는 칸만 바꾼다. 나머지는 조용히 무시한다.

        add() 와 같은 범위 검사를 한다 — 예전엔 고칠 때는 검사가 없어 체중 72.4 를 724 로 고치면
        그대로 저장되고 추세 그래프가 납작해졌다(감사). 범위 밖 수치면 아무것도 바꾸지 않고 False.
        """
        sets, params = [], []
        for k, v in (fields or {}).items():
            if k not in UPDATABLE:
                continue
            if k in ("amount",):
                v = _num(v)
                row = self.get(int(entry_id)) if v is not None else None
                why = range_error((row or {}).get("kind"), v)
                if why:
                    logger.warning("health.update: %s — 저장하지 않음", why)
                    return False
            elif k == "kcal":
                n = _num(v)
                v = int(n) if n is not None and 0 <= n <= KCAL_MAX else None
            elif k == "estimated":
                v = 1 if v else 0
            elif k == "detail":
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False)
                # 잘라 저장하면 JSON 이 깨진다 — 너무 길면 이 칸은 바꾸지 않는다.
                if isinstance(v, str) and len(v) > DETAIL_MAX:
                    logger.warning("health.update: detail 이 %d자를 넘어 그대로 둔다", DETAIL_MAX)
                    continue
            elif isinstance(v, str):
                v = _clip(v, NOTE_MAX if k == "note" else TITLE_MAX)
            sets.append("%s = ?" % k)
            params.append(v)
        if not sets:
            return False
        sets.append("updated_at = ?")
        params.extend([_now(), int(entry_id)])
        try:
            with self._tx() as conn:
                cur = conn.execute(
                    "UPDATE health_entries SET %s WHERE id = ?" % ", ".join(sets), params)
                return cur.rowcount > 0
        except Exception as e:
            logger.error("health.update 실패(%s): %s", entry_id, e, exc_info=True)
            return False

    def delete(self, entry_id: int) -> bool:
        try:
            with self._tx() as conn:
                return conn.execute("DELETE FROM health_entries WHERE id = ?",
                                    (int(entry_id),)).rowcount > 0
        except Exception as e:
            logger.error("health.delete 실패(%s): %s", entry_id, e, exc_info=True)
            return False

    def import_rows(self, rows: List[Dict[str, Any]], source: str = "samsung", *,
                    batch: int = 500, progress=None, cancel=None) -> Dict[str, Any]:
        """외부에서 가져온 기록을 배치로 넣는다. 호출부는 `health_import.py` 다.

        예전 판은 행마다 `add()` 를 불렀는데 세 가지가 문제였다.
        ① dict 를 `**kwargs` 로 그대로 펴서 **예상 밖 키 하나에 `TypeError`** 가 나고, 그
           예외는 `add()` 의 try 바깥에서 터져 임포트 전체를 죽였다. → 화이트리스트로 막는다.
        ② `{added, skipped}` 뿐이라 중복·범위밖·종류불명을 한 칸에 뭉갰다. **"왜 안 들어갔나"
           를 못 말하는 게 이 기능의 최악**이라 사유별로 센다.
        ③ 행마다 `BEGIN IMMEDIATE ~ COMMIT` 이라 수만 행이면 커밋도 수만 번이었다.

        `(source, ext_id)` 부분 유니크 인덱스가 중복을 막는다. 그래서 **`ext_id` 없는 행은
        받지 않는다** — 받으면 재-import 때 조용히 두 배가 된다.

        **셈은 COMMIT 이 실제로 돌아온 뒤에야 사실이 된다.** 루프 전체가 트랜잭션 하나
        안에 있어서, 뒤쪽 배치나 COMMIT 이 실패하면 앞서 넣은 행까지 전부 ROLLBACK 된다.
        그런데 `total_changes` 는 연결 수명 카운터라 ROLLBACK 이 되돌려 주지 않는다 —
        그대로 보고하면 **DB 는 비었는데 화면은 "새로 1,200건 완료"** 라고 쓴다(실측 재현).
        그래서 중간 셈은 `staged` 에 모아 두고 커밋 성공 시에만 result 로 옮긴다.

        반환: `{seen, added, duplicated, rejected, failed, reasons{}, samples[], dropped_keys[]}`
        """
        result: Dict[str, Any] = {"seen": 0, "added": 0, "duplicated": 0, "rejected": 0,
                                  "failed": False, "reasons": {}, "samples": [],
                                  "dropped_keys": []}
        staged = {"added": 0, "duplicated": 0}      # 커밋 전에는 아직 사실이 아니다

        def bad(why: str, row: Dict[str, Any]) -> None:
            result["rejected"] += 1
            result["reasons"][why] = result["reasons"].get(why, 0) + 1
            if len([s for s in result["samples"] if s["reason"] == why]) < 5:
                result["samples"].append({"reason": why, "row": {
                    k: row.get(k) for k in ("kind", "day", "at", "title", "amount")}})

        now = _now()
        src = _clip(source, 20) or "samsung"
        dropped: set = set()
        pending: List[tuple] = []
        total = len(rows or [])

        def flush(conn) -> None:
            if not pending:
                return
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO health_entries(day, at, kind, title, amount, unit,"
                " kcal, estimated, detail, note, source, ext_id, created_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", pending)
            # executemany 의 rowcount 는 못 믿는다. total_changes 차이로 센다.
            got = conn.total_changes - before
            staged["added"] += got
            staged["duplicated"] += len(pending) - got   # 중복과 추가가 정확히 갈린다
            pending.clear()

        try:
            with self._tx() as conn:
                for r in (rows or []):
                    result["seen"] += 1
                    r = r or {}
                    for k in r:
                        if k not in _IMPORT_KEYS:
                            dropped.add(k)              # 죽지 않는다. 이름만 모아 보고한다.
                    kind = str(r.get("kind") or "").strip()
                    if kind not in KINDS:
                        bad("unknown_kind", r)
                        continue
                    ext_id = _clip(r.get("ext_id"), 120)
                    if not ext_id:
                        bad("no_ext_id", r)
                        continue
                    amount = _num(r.get("amount"))
                    lo_hi = LIMITS.get(kind)
                    if amount is not None and lo_hi and not (lo_hi[1] <= amount <= lo_hi[2]):
                        bad("out_of_range", r)
                        continue
                    kcal = _num(r.get("kcal"))
                    if kcal is not None and not (0 <= kcal <= KCAL_MAX):
                        kcal = None                     # 칼로리만 버리고 기록은 남긴다
                        result["reasons"]["kcal_dropped"] = \
                            result["reasons"].get("kcal_dropped", 0) + 1
                    detail = r.get("detail")
                    if isinstance(detail, (dict, list)):
                        try:
                            detail = json.dumps(detail, ensure_ascii=False)
                        except Exception:
                            detail = None
                    pending.append((
                        _clip(r.get("day"), 10) or today_key(),
                        _clip(r.get("at"), 40) or now, kind,
                        _clip(r.get("title"), TITLE_MAX) or "", amount,
                        _clip(r.get("unit"), 12) or (lo_hi[0] if lo_hi else None),
                        int(kcal) if kcal is not None else None,
                        1 if r.get("estimated") else 0, _clip(detail, DETAIL_MAX),
                        _clip(r.get("note"), NOTE_MAX), src, ext_id, now, now))
                    if len(pending) >= max(1, int(batch)):
                        flush(conn)
                        if progress:
                            try:
                                progress(result["seen"], total)
                            except Exception:
                                pass
                        if cancel is not None and cancel.is_set():
                            result["reasons"]["cancelled"] = 1
                            break
                flush(conn)
            # 여기 도달 = COMMIT 이 실제로 돌아왔다. 그제서야 셈이 사실이 된다.
            result["added"] = staged["added"]
            result["duplicated"] = staged["duplicated"]
        except Exception as e:
            logger.error("health.import_rows 실패: %s", e, exc_info=True)
            # 트랜잭션 하나가 통째로 ROLLBACK 됐다 — 한 행도 남지 않았다.
            # rejected/reasons/samples 는 DB 이전에 걸러낸 것이라 그대로 사실이다.
            result["failed"] = True
            result["added"] = 0
            result["duplicated"] = 0
            result["reasons"]["db_error"] = result["reasons"].get("db_error", 0) + 1
        result["dropped_keys"] = sorted(dropped)
        return result

    # ── 읽기 ─────────────────────────────────────────────────────────────────
    @staticmethod
    def _row(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        raw = d.get("detail")
        if raw:
            try:
                d["detail"] = json.loads(raw)
            except Exception:
                pass                      # 문자열 그대로 둔다 — 표시에는 지장 없다
        d["estimated"] = bool(d.get("estimated"))
        return d

    def get(self, entry_id: int) -> Optional[Dict[str, Any]]:
        rows = self._q("SELECT * FROM health_entries WHERE id = ?", (int(entry_id),))
        return self._row(rows[0]) if rows else None

    def day(self, day: str) -> List[Dict[str, Any]]:
        """그날의 모든 기록. 시각순."""
        return [self._row(r) for r in self._q(
            "SELECT * FROM health_entries WHERE day = ? ORDER BY at, id", (str(day),))]

    def totals(self, day: str) -> Dict[str, Any]:
        """그날 요약. **값이 없으면 None 이다 — 0 이 아니다.**

        0 으로 채우면 "안 적은 날" 과 "0 인 날" 이 화면에서 같아 보인다.
        """
        out: Dict[str, Any] = {"intake_kcal": None, "burn_kcal": None,
                               "weight": None, "sleep": None, "water": None,
                               "exercise_min": None, "counts": {}}
        try:
            for r in self._q(
                    "SELECT kind, COUNT(*) n, SUM(kcal) kc, SUM(amount) am,"
                    " MAX(at) last_at FROM health_entries WHERE day = ? GROUP BY kind",
                    (str(day),)):
                k = r["kind"]
                out["counts"][k] = r["n"]
                if k == "meal":
                    out["intake_kcal"] = r["kc"]
                elif k == "exercise":
                    out["burn_kcal"] = r["kc"]
                    out["exercise_min"] = r["am"]
                elif k == "sleep":
                    out["sleep"] = r["am"]
                elif k == "water":
                    out["water"] = r["am"]
            # 체중은 합이 아니라 **그날 마지막 값**이다.
            w = self._q("SELECT amount FROM health_entries WHERE day = ? AND kind = 'body'"
                        " AND amount IS NOT NULL ORDER BY at DESC, id DESC LIMIT 1", (str(day),))
            if w:
                out["weight"] = w[0]["amount"]
        except Exception as e:
            logger.error("health.totals 실패(%s): %s", day, e, exc_info=True)
        return out

    def range_totals(self, from_day: str, to_day: str) -> List[Dict[str, Any]]:
        """스파크라인용 일별 집계. 기록이 없는 날은 **행이 없다**(호출부가 채운다)."""
        try:
            return [dict(r) for r in self._q(
                "SELECT day,"
                " SUM(CASE WHEN kind='meal'     THEN kcal   END) intake_kcal,"
                " SUM(CASE WHEN kind='exercise' THEN kcal   END) burn_kcal,"
                " SUM(CASE WHEN kind='exercise' THEN amount END) exercise_min,"
                " MAX(CASE WHEN kind='body'     THEN amount END) weight,"
                " SUM(CASE WHEN kind='sleep'    THEN amount END) sleep,"
                " SUM(CASE WHEN kind='water'    THEN amount END) water"
                " FROM health_entries WHERE day BETWEEN ? AND ? GROUP BY day ORDER BY day",
                (str(from_day), str(to_day)))]
        except Exception as e:
            logger.error("health.range_totals 실패: %s", e, exc_info=True)
            return []

    # ── 목표 ─────────────────────────────────────────────────────────────────
    def goals(self) -> Dict[str, float]:
        """정해 둔 목표만 돌려준다. **안 정한 것은 키가 아예 없다** — 0 을 채우면
        '목표 0 kcal' 이 되어 화면이 달성률 무한대를 그린다."""
        try:
            return {r["key"]: r["value"] for r in self._q("SELECT key, value FROM health_goals")
                    if r["key"] in GOALS}
        except Exception as e:
            logger.error("health.goals 실패: %s", e, exc_info=True)
            return {}

    def set_goals(self, fields: Dict[str, Any]) -> Dict[str, float]:
        """목표를 저장한다. 빈 값(None/'')은 **그 목표를 지우는 것**으로 본다 —
        사용자가 칸을 비웠는데 옛 목표가 남아 있으면 화면이 유령 분모를 쓴다."""
        now = _now()
        try:
            with self._tx() as conn:
                for k, v in (fields or {}).items():
                    if k not in GOALS:
                        continue
                    num = _num(v)
                    if num is None:
                        conn.execute("DELETE FROM health_goals WHERE key = ?", (k,))
                        continue
                    lo, hi = GOALS[k][3], GOALS[k][4]
                    if not (lo <= num <= hi):
                        logger.warning("health.set_goals: %s=%s 가 범위(%s~%s) 밖 — 무시",
                                       k, num, lo, hi)
                        continue
                    conn.execute(
                        "INSERT INTO health_goals(key, value, updated_at) VALUES(?,?,?)"
                        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                        " updated_at = excluded.updated_at", (k, num, now))
        except Exception as e:
            logger.error("health.set_goals 실패: %s", e, exc_info=True)
        return self.goals()

    def progress(self, day: str) -> Dict[str, Any]:
        """그날의 목표 대비 진행. 목표가 없는 항목은 **결과에 없다.**

        `exercise_days` 만 주 단위다 — 최근 7일에 운동한 날 수를 센다.
        `weight` 는 달성률이 아니라 **남은 거리**를 준다(72.4 → 70.0 이면 2.4 kg).
        """
        out: Dict[str, Any] = {}
        try:
            g = self.goals()
            if not g:
                return out
            t = self.totals(day)
            cur = {
                "kcal_in": t.get("intake_kcal"),
                "kcal_burn": t.get("burn_kcal"),
                "exercise_min": t.get("exercise_min"),
                "water": t.get("water"),
                "sleep": t.get("sleep"),
                "weight": t.get("weight"),
            }
            if "exercise_days" in g:
                # 그날 기준 7일 — 시작을 '오늘-6일'로 고정해 두면 지난 날짜를 볼 때 범위가 비어 '주 운동 0일'이었다(감사).
                try:
                    base = datetime.strptime(day, "%Y-%m-%d")
                except (TypeError, ValueError):
                    base = datetime.now()
                start = (base - timedelta(days=6)).strftime("%Y-%m-%d")
                rows = self.range_totals(start, day)
                cur["exercise_days"] = sum(1 for r in rows if (r.get("exercise_min") or 0) > 0)
            for k, target in g.items():
                spec = GOALS.get(k)
                if not spec:
                    continue
                direction, label, unit = spec[0], spec[1], spec[2]
                v = cur.get(k)
                item = {"key": k, "label": label, "unit": unit, "direction": direction,
                        "target": target, "current": v}
                if v is None:
                    item["state"] = "none"            # 아직 안 적었다 ≠ 0
                elif direction == "target":
                    item["remain"] = round(v - target, 1)
                    item["state"] = "hit" if abs(v - target) < 0.05 else "away"
                else:
                    pct = (v / target) if target else 0
                    item["pct"] = round(pct * 100)
                    if direction == "at_most":
                        item["state"] = "over" if pct > 1 else "ok"
                    else:
                        item["state"] = "hit" if pct >= 1 else "under"
                out[k] = item
        except Exception as e:
            logger.error("health.progress 실패(%s): %s", day, e, exc_info=True)
        return out

    def summary(self, days: int = 7) -> Dict[str, Any]:
        """최근 N일 요약. AI 읽기 도구와 '오늘 요약' 카드가 같이 쓴다."""
        try:
            end = datetime.now()
            start = end - timedelta(days=max(1, int(days)) - 1)
            f, t = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
            rows = self.range_totals(f, t)
            ex_days = [r for r in rows if (r.get("exercise_min") or 0) > 0]
            weights = [r["weight"] for r in rows if r.get("weight") is not None]
            intakes = [r["intake_kcal"] for r in rows if r.get("intake_kcal") is not None]
            sleeps = [r["sleep"] for r in rows if r.get("sleep") is not None]
            return {
                "from": f, "to": t, "days": len(rows),
                "exercise_days": len(ex_days),
                "exercise_min_total": sum(r.get("exercise_min") or 0 for r in ex_days),
                "intake_kcal_avg": (sum(intakes) / len(intakes)) if intakes else None,
                "weight_first": weights[0] if weights else None,
                "weight_last": weights[-1] if weights else None,
                "sleep_avg": (sum(sleeps) / len(sleeps)) if sleeps else None,
                "total_entries": sum(1 for _ in self._q(
                    "SELECT 1 FROM health_entries WHERE day BETWEEN ? AND ?", (f, t))),
            }
        except Exception as e:
            logger.error("health.summary 실패: %s", e, exc_info=True)
            return {}
