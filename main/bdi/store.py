"""main/bdi/store.py — Intention 영속 저장소 (설계서 §16, 부록 C).

**이 모듈이 지켜야 하는 것 네 가지.** 전부 "나중에 조용히 깨지는" 종류라 앞에 적는다.

1. **ORC-901 — 옛 UI 계약은 영원하다.** 저장소에 `bdi_tab.js` 사본이 `dist/` 와
   `dist_electron/win-unpacked/` 에 2벌 더 있고(`dist_tts/` 사본은 팩과 함께 삭제됨)
   패키징된 앱은 그중 아무 것이나 돌 수 있다. 그것들은 `state.intention.action` 단수 하나만 읽는다.
   그래서 새 테이블을 만들더라도 **`session_state` 의 `intention:{cid}` KV 를 계속
   써 준다**(미러). 신 UI 는 표를 읽고 구 UI 는 KV 를 읽어 **버전 협상 없이 둘 다 산다.**

2. **ORC-903/904 — `intention:` 키의 writer 는 여기 하나뿐이고, 본 테이블과 미러는
   같은 트랜잭션에서 쓴다.** 둘이 갈라지면 신 UI 와 구 UI 가 다른 말을 하고, 그건
   버그로 보이는 게 아니라 **버그다.**

3. **ORC-907 — 레거시 KV 를 지우지 않는다.** 그것이 "옛 빌드로 되돌려도 그대로 돈다"
   를 보장하는 유일한 안전 속성이다. 마이그레이션은 **읽기만** 한다.

4. **ORC-910-b — 채번은 자기 트랜잭션을 열지 않는다.** `sqlite3.Connection` 을
   컨텍스트 매니저로 쓰면 정상 종료 시 `commit()` 이 호출되고, 그것이 바깥
   트랜잭션까지 끊는다. 그러면 (a) 마이그레이션에서 백필 첫 행이 DDL 트랜잭션을
   끊고, (b) 런타임에서 미러 쓰기 **전에** COMMIT 이 나가 2번이 깨진다.
   그래서 이 파일은 `with conn:` 을 **한 번도 쓰지 않고** `_tx()` 만 쓴다.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Any, Dict, List, Optional, Sequence

from .model import (CLOSED_STATUSES, OPEN_STATUSES, SOURCES, STATUSES,
                    Intention, is_valid_transition)

logger = logging.getLogger(__name__)

__all__ = ["IntentionStore", "SCHEMA_VERSION"]

SCHEMA_VERSION = 1

# 백필된 행이 "최근 것" 인지 표시하는 기준. **상태를 가르지는 않는다** — 아래 참조.
LEGACY_FRESH_WITHIN_DAYS = 2

# 의도 하나가 가질 수 있는 기억 행 수 (§11.6 — findings 무한 누적 방지).
MEMORY_CAP = 40

# `status_reason` 은 **짧은 기계 사유**다(설계서 §6.2: topic_drift / user_stop /
# agent_error / stale / app_restart …). 산문 결과물이 아니다.
# 이 상한이 없던 동안 Agent 의 LLM 출력 전문이 그대로 들어갔고, 같은 문자열이 네 곳
# (status_reason · artifact · finding · events.detail)에 중복 저장됐다(실측).
# 80자로 자르는 이유: 사람이 목록에서 한눈에 훑을 수 있는 길이이자, 산문이 들어오면
# 반드시 잘려서 **눈에 띄게** 하기 위해서다. 산문은 events.detail(500자)에 남는다.
STATUS_REASON_MAX = 80

_DDL = """
CREATE TABLE IF NOT EXISTS bdi_seq (
    name   TEXT PRIMARY KEY,
    value  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS intentions (
    id                  TEXT PRIMARY KEY,
    conversation_id     TEXT NOT NULL,
    goal                TEXT NOT NULL,
    capability          TEXT,
    args                TEXT,
    reason              TEXT,
    done_when           TEXT,
    done_signals        TEXT,
    status              TEXT NOT NULL,
    status_reason       TEXT,
    proactive           INTEGER NOT NULL DEFAULT 0,
    source              TEXT NOT NULL DEFAULT 'tool',
    priority            INTEGER NOT NULL DEFAULT 0,
    miss_streak         INTEGER NOT NULL DEFAULT 0,
    replan_count        INTEGER NOT NULL DEFAULT 0,
    suspicious_advance  INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    last_advanced_at    TEXT,
    closed_at           TEXT
);
CREATE INDEX IF NOT EXISTS idx_intent_conv_status
    ON intentions(conversation_id, status, updated_at);

CREATE TABLE IF NOT EXISTS intention_memory (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    intention_id     TEXT NOT NULL,
    conversation_id  TEXT NOT NULL,
    seq              INTEGER NOT NULL,
    kind             TEXT NOT NULL,
    key              TEXT,
    text             TEXT NOT NULL,
    source_tool      TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_intmem_intent ON intention_memory(intention_id, seq);
CREATE INDEX IF NOT EXISTS idx_intmem_conv   ON intention_memory(conversation_id);

CREATE TABLE IF NOT EXISTS intention_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    intention_id     TEXT NOT NULL,
    conversation_id  TEXT NOT NULL,
    at               TEXT NOT NULL,
    from_status      TEXT,
    to_status        TEXT,
    trigger          TEXT,
    detail           TEXT
);
CREATE INDEX IF NOT EXISTS idx_intev_intent ON intention_events(intention_id, at);
CREATE INDEX IF NOT EXISTS idx_intev_conv   ON intention_events(conversation_id);
"""

# `executescript()` 로 돌리면 안 된다 — 그 메서드는 **대기 중인 트랜잭션을 암묵
# COMMIT** 한 뒤 스크립트를 실행한다. 그러면 `BEGIN IMMEDIATE` 로 연 마이그레이션
# 트랜잭션이 DDL 직전에 끊겨 "DDL 과 user_version 은 같은 트랜잭션"(ORC-906)이
# 무효가 되고, 중간에 죽으면 표는 생겼는데 버전은 0 인 상태로 남는다.
_DDL_STATEMENTS = [s.strip() for s in _DDL.split(";") if s.strip()]


def _now() -> str:
    return datetime.now().isoformat()


def _short_reason(reason: Optional[str]) -> str:
    """`status_reason` 에 저장할 형태 — 첫 줄만, 공백 압축, `STATUS_REASON_MAX` 절단.

    여러 줄짜리 산문이 들어와도 표에는 한 줄만 남는다. 전문을 잃지는 않는다 —
    `transition` 이 같은 트랜잭션에서 `intention_events.detail` 에 원문을 넣는다.
    """
    s = " ".join(str(reason or "").split())
    return s[:STATUS_REASON_MAX]


class IntentionStore:
    """의도 표 + `intention:` KV 미러의 유일한 소유자.

    자기 연결을 쓴다(ORC-905). `ConversationStateTracker` 의 연결을 빌리지 않는 이유는
    그쪽이 **하나의 연결을 세 스레드가 공유**하는 형태라, 여기서 `BEGIN IMMEDIATE` 를
    걸면 남의 스레드가 쓰던 트랜잭션에 얹혀 버리기 때문이다.
    """

    def __init__(self, db_path: str, *, wal: bool = True, timeout: float = 10.0):
        self.db_path = Path(db_path)
        # 도구 호출 스레드·사후 데몬·sweeper 가 함께 쓴다.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False,
                                     timeout=timeout, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        # 재진입 가능해야 한다 — create() 안에서 next_id() 가 다시 _tx() 를 부른다.
        self._lock = threading.RLock()
        self.wal_enabled = False
        # 상태 전이가 **커밋된 뒤** 불린다: (intention, from_status, trigger).
        # ORC-603 이 "발화 요청은 전이 시점에만" 을 요구하는데, 전이는 도구·규칙·
        # sweeper 세 경로에서 일어난다. 여기 한 곳에 걸어야 셋 다 덮인다.
        self.on_transition = None
        self._conn.execute("PRAGMA busy_timeout = %d" % int(timeout * 1000))
        if wal:
            self._enable_wal()

    # ── 연결·트랜잭션 ────────────────────────────────────────────────────────
    def _enable_wal(self) -> None:
        """WAL 은 **DB 파일에 눌러붙는 설정**이라 다른 소비자(usage_tracker, user_mode,
        location_service, memory_graph)에게도 적용된다. 못 켜면 그냥 포기한다 —
        Phase 1 폐기 조건이 정확히 그것을 지시한다(busy_timeout 만으로 간다)."""
        try:
            mode = self._conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            self.wal_enabled = str(mode).lower() == "wal"
            if not self.wal_enabled:
                logger.warning("WAL 전환 실패(journal_mode=%s) — busy_timeout 만으로 진행", mode)
        except Exception as e:
            logger.warning("WAL 전환 예외(무시): %s", e)

    @contextmanager
    def _tx(self):
        """`BEGIN IMMEDIATE` ~ `COMMIT`. 중첩되면 **바깥 트랜잭션에 합류**한다.

        `with self._conn:` 을 쓰지 않는 이유는 파일 머리말 4번. 여기서 IMMEDIATE 를
        쓰는 것은 지연 승격(deferred → write) 때 나는 `SQLITE_BUSY` 를 없애기 위해서다.
        """
        with self._lock:                      # RLock — 같은 스레드 재진입 허용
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
                    # COMMIT 이 실패하면(SQLITE_BUSY 등) 되돌린다 — 그대로 두면 연결이 트랜잭션 안에 남아 이후의
                    # _tx 가 전부 '중첩'으로 보고 영영 커밋하지 않고, 쓰기 락을 쥔 채 state.db 를 막았다(감사).
                    try:
                        self._conn.execute("COMMIT")
                    except BaseException:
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

    # ── 마이그레이션 ─────────────────────────────────────────────────────────
    def migrate(self) -> bool:
        """`user_version` 게이트(ORC-906). 이미 올라가 있으면 아무 것도 하지 않는다.

        반환: 이번 호출이 실제로 스키마를 올렸는가.
        """
        cur = self._user_version()
        if cur >= SCHEMA_VERSION:
            return False

        self._backup(cur)                     # 실패해도 진행을 막지는 않는다(아래 참조)

        # DDL 과 백필과 user_version 갱신이 **하나의 트랜잭션**이다(ORC-906).
        # 도중에 죽으면 통째로 없던 일이 되어, 다음 기동이 v=0 에서 다시 시작한다.
        with self._tx() as conn:
            for stmt in _DDL_STATEMENTS:
                conn.execute(stmt)
            n = self._backfill_legacy(conn)
            conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        logger.info("BDI 스키마 마이그레이션 %d → %d (레거시 백필 %d건, WAL=%s)",
                    cur, SCHEMA_VERSION, n, self.wal_enabled)
        return True

    def _user_version(self) -> int:
        try:
            return int(self._q("PRAGMA user_version")[0][0])
        except Exception:
            return 0

    def _backup(self, from_version: int) -> Optional[Path]:
        """마이그레이션 전 DB 사본. `user_version` 이 오르면 다시는 안 하므로 1회뿐이다.

        파일 복사가 아니라 `Connection.backup()` 을 쓴다 — 다른 스레드가 쓰는 중인
        DB 를 `shutil.copy2` 로 뜨면 **찢어진 사본**이 나온다. 그게 되돌릴 곳이면
        백업을 안 한 것만 못하다.
        """
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            d = self.db_path.parent / ("_db_backup_%s" % stamp)
            d.mkdir(parents=True, exist_ok=True)
            dst = d / self.db_path.name
            tgt = sqlite3.connect(str(dst))
            try:
                # `with sqlite3.connect(...)` 는 커밋만 하고 **닫지 않는다**.
                # 백업 대상 파일 핸들이 열린 채 남으면 Windows 에서 그 폴더를 못 지운다.
                self._conn.backup(tgt)
            finally:
                tgt.close()
            logger.info("마이그레이션 전 DB 백업: %s (v%d)", dst, from_version)
            return dst
        except Exception as e:
            # 백업 실패로 기동을 막지는 않는다. 이 마이그레이션은 **추가만** 하고
            # 기존 테이블·키를 하나도 건드리지 않으므로 손실 위험이 사실상 없다.
            logger.warning("마이그레이션 전 백업 실패(계속 진행): %s", e)
            return None

    def _backfill_legacy(self, conn: sqlite3.Connection) -> int:
        """옛 `intention:{cid}` KV → `source='legacy'` 행.

        멱등이다(ORC-907) — cid 마다 legacy 행이 이미 있으면 건너뛴다. ID 는 레거시도
        **같은 시퀀스**에서 받는다(ORC-910-a). `I-legacy-<cid>` 같은 별도 형식을 두면
        어느 파서든 언젠가 깨진다.

        **전부 `suspended` 로 들어온다.** 설계서 부록 C 의 절차는 "최근 N일 이내면
        active" 라고 적혀 있으나 그건 §6.5 와 어긋난다 — 옛 `intention:{cid}` KV 는
        전부 **사후 추출기의 산물**이고, §6.5 는 사후 의도를 `suspended` 로만 만들어
        프롬프트에 주입하지 않기로 정했다.

        `active` 로 되살리면 업그레이드 첫 기동에 최근 대화마다 의도가 하나씩 살아나는데,
        그것들은 `done_when` 도 `capability` 도 없고 **아무 규칙도 그것을 닫지 못한다.**
        Phase 7 종료조건이 0 이어야 한다고 못박은 유령 의도를 마이그레이션이 직접
        만들어 내는 꼴이다. 최근/오래됨은 `status_reason` 에만 남긴다.

        **KV 는 읽기만 한다.** 지우지도 고치지도 않는다.
        """
        try:
            rows = conn.execute(
                "SELECT key, value, updated_at FROM session_state "
                "WHERE key LIKE 'intention:%'").fetchall()
        except sqlite3.OperationalError:
            return 0                          # session_state 가 아직 없는 새 DB

        done = {r["conversation_id"] for r in conn.execute(
            "SELECT DISTINCT conversation_id FROM intentions WHERE source = 'legacy'")}
        fresh_after = datetime.now() - timedelta(days=LEGACY_FRESH_WITHIN_DAYS)
        n = 0
        for r in rows:
            cid = (r["key"].split(":", 1) + [""])[1]
            if not cid or cid in done:
                continue
            try:
                payload = json.loads(r["value"] or "{}") or {}
            except Exception:
                payload = {}
            goal = (payload.get("action") or "").strip()
            if not goal:
                continue                      # 빈 의도는 되살릴 것이 없다
            ts = payload.get("updated_at") or r["updated_at"] or ""
            fresh = _parse_ts(ts, fresh_after)
            new_id = self.next_id("I", "intention")
            self._insert(conn, Intention(
                id=new_id,
                conversation_id=cid,
                goal=goal[:500],
                status="suspended",
                reason=(payload.get("reason") or "")[:500],
                proactive=bool(payload.get("proactive")),
                source="legacy",
                status_reason="legacy_backfill_%s" % ("fresh" if fresh else "stale"),
                created_at=ts or _now(),
                updated_at=ts or _now(),
            ))
            self._event(conn, new_id, cid, None, "suspended", "system",
                        "intention:%s KV 에서 백필(%s)" % (cid, "최근" if fresh else "오래됨"))
            done.add(cid)
            n += 1
        return n

    # ── 채번 ─────────────────────────────────────────────────────────────────
    def next_id(self, prefix: str, name: str = "intention") -> str:
        """ORC-910. **자기 트랜잭션을 열지 않는다**(ORC-910-b) — 호출자가 이미 연
        트랜잭션 안에서 두 문만 실행하고, 그래서 채번은 언제나 호출자와 함께
        커밋되거나 함께 사라진다."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO bdi_seq(name, value) VALUES(?, 1) "
                "ON CONFLICT(name) DO UPDATE SET value = value + 1", (name,))
            v = self._conn.execute(
                "SELECT value FROM bdi_seq WHERE name = ?", (name,)).fetchone()[0]
        return "%s-%04d" % (prefix, v)

    # ── 쓰기 ─────────────────────────────────────────────────────────────────
    def create(self, conversation_id: str, goal: str, *, mirror: bool = True,
               max_active: Optional[int] = None,
               twin_of: Optional[Callable[[str, List[Dict[str, Any]]], Optional[Dict[str, Any]]]] = None,
               outcome: Optional[Dict[str, Any]] = None,
               **fields) -> Optional[Intention]:
        """의도 하나를 만든다. 표 INSERT · 이벤트 · KV 미러가 **한 트랜잭션**이다(ORC-904).

        `mirror=False` 는 마이그레이션 백필 전용이다 — 백필은 KV 를 **읽기만** 해야
        하는데(ORC-907), 미러를 켜면 방금 읽은 값을 다시 쓰면서 `reason`·`turn` 같은
        필드를 떨어뜨려 **BDI 탭 표시가 전과 달라진다**(Phase 1 종료조건 1 위반).

        `max_active` 를 주면 ORC-108 을 적용한다 — 한도를 넘으면 **가장 오래
        진전이 없던** active 를 `suspended(displaced)` 로 밀어낸다. 밀어내기와
        생성이 **같은 트랜잭션**이라, 중간에 죽어 한도를 넘긴 채 남는 일이 없다.
        """
        goal = (goal or "").strip()
        if not conversation_id or not goal:
            logger.warning("create: cid/goal 이 비어 무시 (cid=%r)", conversation_id)
            return None
        status = fields.pop("status", "active")
        if status not in STATUSES:
            status = "active"
        source = fields.pop("source", "tool")
        if source not in SOURCES:
            source = "tool"
        now = _now()
        try:
            with self._tx() as conn:
                # ORC-108-b — 쌍둥이 검사는 **이 트랜잭션 안**이어야 한다.
                # 밖에서 조회하고 여기서 INSERT 하면 check-then-act 다: `_q` 와 `_tx`
                # 는 별개 임계구역이라 동시 호출이 둘 다 통과한다. 실측 사고는 같은 턴
                # 2.19초 간격이었고, 사후 데몬·Runner·채팅 스레드가 같은 store 를 쓴다.
                if twin_of is not None:
                    row = twin_of(goal, [dict(r) for r in conn.execute(
                        "SELECT * FROM intentions WHERE conversation_id = ?"
                        " AND status IN (?, ?)", (conversation_id, *OPEN_STATUSES))])
                    if row:
                        logger.info("create: 쌍둥이 의도 발견 → 새로 만들지 않음 (%s)",
                                    row.get("id"))
                        if outcome is not None:
                            outcome["duplicate"] = True
                        return Intention.from_row(row)
                if max_active and status == "active":
                    self._displace(conn, conversation_id, max_active)
                it = Intention(
                    id=self.next_id("I", "intention"),
                    conversation_id=conversation_id,
                    goal=goal[:500],
                    status=status,
                    source=source,
                    created_at=now,
                    updated_at=now,
                    **{k: v for k, v in fields.items() if k in Intention.__dataclass_fields__},
                )
                self._insert(conn, it)
                self._event(conn, it.id, conversation_id, None, status,
                            fields.get("trigger", "tool"), goal[:200])
                if mirror:
                    self._refresh_mirror(conn, conversation_id)
            if outcome is not None:
                outcome["duplicate"] = False
            return it
        except Exception as e:
            logger.error("intention 생성 실패(cid=%s): %s", conversation_id, e, exc_info=True)
            return None

    def _displace(self, conn: sqlite3.Connection, cid: str, max_active: int) -> int:
        """ORC-108 — active 한도를 지키려고 오래 방치된 것부터 `suspended` 로 민다.

        새로 하나가 들어올 자리를 만드는 것이므로 한도는 `max_active - 1` 까지 줄인다.
        고르는 기준은 `last_advanced_at` 이고, 한 번도 진전이 없으면 `created_at` 을 쓴다
        — `updated_at` 을 쓰면 방금 규칙이 `miss_streak` 만 건드린 의도가 "최근 것" 으로
        보여, **가장 진전 없는 것이 오히려 살아남는다.**
        """
        rows = conn.execute(
            "SELECT id FROM intentions WHERE conversation_id = ? AND status = 'active'"
            " ORDER BY priority DESC, COALESCE(last_advanced_at, created_at) DESC",
            (cid,)).fetchall()
        victims = rows[max(0, max_active - 1):]
        for r in victims:
            conn.execute(
                "UPDATE intentions SET status = 'suspended', status_reason = 'displaced',"
                " updated_at = ? WHERE id = ?", (_now(), r["id"]))
            self._event(conn, r["id"], cid, "active", "suspended", "rule",
                        "동시 활성 한도(%d) 초과로 밀어냄" % max_active)
        return len(victims)

    # 갱신을 허용하는 컬럼. **화이트리스트다** — `update_intention` 도구가 모델이 준
    # dict 를 그대로 흘려보내는 경로라, 여기가 열려 있으면 모델이 `status` 나
    # `source` 를 직접 바꿔 전이 규칙(§6.3)을 통째로 우회할 수 있다.
    UPDATABLE = ("goal", "capability", "args", "reason", "done_when",
                 "done_signals", "priority", "proactive")

    def update(self, intention_id: str, *, trigger: str = "tool",
               detail: str = "", **fields) -> Optional[Intention]:
        """계획 변경(= 모델이 수행한 재계획, §9.5). `replan_count` 를 올린다.

        상태는 바꾸지 않는다 — 상태 변화는 `transition()` 한 곳에서만 일어나야
        `intention_events` 가 실제 전이 이력이 된다(ORC-105).
        """
        sets, params = [], []
        for k, v in fields.items():
            if k not in self.UPDATABLE or v is None:
                continue
            if k in ("args", "done_signals"):
                v = json.dumps(v, ensure_ascii=False) if v else None
            elif k == "proactive":
                v = int(bool(v))
            elif k == "priority":
                v = int(v)
            elif isinstance(v, str):
                v = v[:500]
            sets.append("%s = ?" % k)
            params.append(v)
        if not sets:
            return self.get(intention_id)
        sets += ["replan_count = replan_count + 1", "updated_at = ?"]
        params.append(_now())
        params.append(intention_id)
        try:
            with self._tx() as conn:
                row = conn.execute(
                    "SELECT conversation_id, status FROM intentions WHERE id = ?",
                    (intention_id,)).fetchone()
                if row is None:
                    return None
                conn.execute("UPDATE intentions SET %s WHERE id = ?" % ", ".join(sets),
                             params)
                self._event(conn, intention_id, row["conversation_id"],
                            row["status"], row["status"], trigger,
                            detail or ("재계획: " + ", ".join(sorted(fields))))
                if row["status"] == "active":
                    self._refresh_mirror(conn, row["conversation_id"])
            return self.get(intention_id)
        except Exception as e:
            logger.error("update 실패(%s): %s", intention_id, e, exc_info=True)
            return None

    def _insert(self, conn: sqlite3.Connection, it: Intention) -> None:
        conn.execute(
            "INSERT INTO intentions(id, conversation_id, goal, capability, args, reason,"
            " done_when, done_signals, status, status_reason, proactive, source, priority,"
            " miss_streak, replan_count, suspicious_advance, created_at, updated_at,"
            " last_advanced_at, closed_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (it.id, it.conversation_id, it.goal, it.capability,
             json.dumps(it.args, ensure_ascii=False) if it.args else None,
             it.reason, it.done_when,
             json.dumps(it.done_signals, ensure_ascii=False) if it.done_signals else None,
             it.status, it.status_reason, int(bool(it.proactive)), it.source,
             int(it.priority), int(it.miss_streak), int(it.replan_count),
             int(it.suspicious_advance), it.created_at, it.updated_at,
             it.last_advanced_at, it.closed_at))

    def _event(self, conn: sqlite3.Connection, intention_id: str, cid: str,
               frm: Optional[str], to: Optional[str], trigger: str, detail: str = "") -> None:
        conn.execute(
            "INSERT INTO intention_events(intention_id, conversation_id, at,"
            " from_status, to_status, trigger, detail) VALUES(?,?,?,?,?,?,?)",
            (intention_id, cid, _now(), frm, to, trigger, (detail or "")[:500]))

    def transition(self, intention_id: str, to: str, reason: str,
                   trigger: str = "rule", detail: str = "") -> bool:
        """상태 전이. **멱등**이고, 닫힌 의도는 되살리지 않는다(model.VALID_TRANSITIONS).

        반환: 실제로 행이 바뀌었는가. 같은 상태로의 재요청은 `False` 다 — 호출자가
        이것을 보고 "이번엔 아무 일도 없었다" 를 알 수 있어야 이벤트 로그가 안 부푼다.

        **`reason` 은 짧은 기계 사유고 `detail` 이 산문이다** (설계서 §6.2).
        이 둘을 한 인자로 받던 시절 Agent 의 LLM 출력 전문이 그대로 `status_reason` 에
        들어갔다. 실측:

            I-0005.status_reason = "아, 일정과는 약간 다른 요청이네요. 'Project Jarvis'와
                                    관련된 기술을 다룬 학술 논문을 찾고 싶으신가 보죠? 하…"

        이건 '왜 이 상태가 되었나' 가 아니라 캐릭터 대사다. 게다가 같은 문자열이 네 곳
        (status_reason · artifact · finding · events.detail)에 중복 저장됐다.

        이제 `reason` 은 `STATUS_REASON_MAX` 로 잘리고 개행이 압축된다. 산문은
        `detail`(없으면 reason 원문)로 `intention_events.detail` 500자에 남는다 —
        ORC-516 이 요구하는 진단이 거기 온전히 보존돼야 한다.
        """
        if to not in STATUSES:
            logger.warning("transition: 알 수 없는 상태 %r", to)
            return False
        try:
            with self._tx() as conn:
                row = conn.execute(
                    "SELECT conversation_id, status FROM intentions WHERE id = ?",
                    (intention_id,)).fetchone()
                if row is None:
                    return False
                frm, cid = row["status"], row["conversation_id"]
                if frm == to:
                    return False                       # 멱등 — 이벤트도 남기지 않는다
                if not is_valid_transition(frm, to):
                    logger.info("transition 거부: %s %s → %s", intention_id, frm, to)
                    return False
                closed = _now() if to in CLOSED_STATUSES else None
                conn.execute(
                    "UPDATE intentions SET status = ?, status_reason = ?, updated_at = ?,"
                    " closed_at = COALESCE(?, closed_at) WHERE id = ?",
                    (to, _short_reason(reason), _now(), closed, intention_id))
                if to == "dropped":
                    # §11.3 — 사용자가 그만두게 한 작업의 산출물은 **함께 사라진다.**
                    # 프라이버시이자 쓰레기 수거다. 같은 트랜잭션이라 "의도는 dropped 인데
                    # 읽은 내용은 남아 있는" 중간 상태가 존재하지 않는다.
                    # `completed` 는 지우지 않는다 — 그건 결과물이다.
                    conn.execute("DELETE FROM intention_memory WHERE intention_id = ?",
                                 (intention_id,))
                # 이벤트에는 **자르지 않은 원문**을 남긴다. status_reason 은 80자 기계
                # 사유지만, 왜 실패했는지의 진단(ORC-516)은 여기 500자에 온전히 있어야 한다.
                self._event(conn, intention_id, cid, frm, to, trigger, detail or reason)
                self._refresh_mirror(conn, cid)        # 같은 트랜잭션 — ORC-904
        except Exception as e:
            logger.error("transition 실패(%s → %s): %s", intention_id, to, e, exc_info=True)
            return False

        # 콜백은 **커밋 뒤·락 밖**에서 부른다. 트랜잭션 안에서 부르면 (a) 콜백이 느릴 때
        # 다른 스레드의 쓰기가 통째로 막히고, (b) 콜백이 store 를 다시 만지면 자기
        # 트랜잭션에 얹혀 예상 못 한 원자성을 만든다.
        if self.on_transition:
            try:
                self.on_transition(self.get(intention_id), frm, trigger)
            except Exception as e:
                logger.debug("전이 콜백 실패(무시): %s", e)
        return True

    def reopen(self, intention_id: str, reason: str) -> bool:
        """ORC-305 복구 창 — sweeper 가 잘못 닫은 의도를 **한 번만** 되살린다.

        `transition()` 이 아니라 별도 메서드인 이유: `completed → active` 는
        `VALID_TRANSITIONS` 가 금지하는 전이다(§6.3). 그 규칙을 느슨하게 만드는 대신
        **예외를 눈에 보이는 함수 하나로** 격리한다 — 규칙을 넓히면 다른 모든 경로에서도
        닫힌 의도가 되살아나고, 그러면 sweeper 와 재숙고가 같은 행을 무한히 다시 만진다.

        두 가지로 좁힌다:
          · sweeper 가 닫은 것만 (`trigger='sweeper'` 이벤트가 있어야 한다)
          · **창은 한 번만** 열린다 (`sweeper_reopen` 이벤트가 이미 있으면 거부)
        """
        try:
            with self._tx() as conn:
                row = conn.execute(
                    "SELECT conversation_id, status FROM intentions WHERE id = ?",
                    (intention_id,)).fetchone()
                if row is None or row["status"] != "completed":
                    return False
                evs = conn.execute(
                    "SELECT trigger, to_status FROM intention_events WHERE intention_id = ?",
                    (intention_id,)).fetchall()
                closed_by_sweeper = any(e["trigger"] == "sweeper" and e["to_status"] == "completed"
                                        for e in evs)
                already = any(e["trigger"] == "sweeper_reopen" for e in evs)
                if not closed_by_sweeper or already:
                    return False
                conn.execute(
                    "UPDATE intentions SET status = 'active', status_reason = ?,"
                    " closed_at = NULL, updated_at = ?, miss_streak = 0 WHERE id = ?",
                    ((reason or "복구 창")[:300], _now(), intention_id))
                self._event(conn, intention_id, row["conversation_id"],
                            "completed", "active", "sweeper_reopen", reason)
                self._refresh_mirror(conn, row["conversation_id"])
            return True
        except Exception as e:
            logger.error("reopen 실패(%s): %s", intention_id, e, exc_info=True)
            return False

    def touch(self, intention_id: str, *, advanced: bool = False,
              miss_streak: Optional[int] = None,
              suspicious: bool = False, replanned: bool = False) -> bool:
        """규칙·도구가 부르는 가벼운 갱신. 상태를 바꾸지 않으므로 미러도 건드리지 않는다."""
        sets = ["updated_at = ?"]
        params: List[Any] = [_now()]
        if advanced:
            sets.append("last_advanced_at = ?")
            params.append(_now())
        if miss_streak is not None:
            sets.append("miss_streak = ?")
            params.append(int(miss_streak))
        if suspicious:
            sets.append("suspicious_advance = suspicious_advance + 1")
        if replanned:
            sets.append("replan_count = replan_count + 1")
        params.append(intention_id)
        try:
            with self._tx() as conn:
                cur = conn.execute(
                    "UPDATE intentions SET %s WHERE id = ?" % ", ".join(sets), params)
                return cur.rowcount > 0
        except Exception as e:
            logger.error("touch 실패(%s): %s", intention_id, e)
            return False

    # ── 읽기 ─────────────────────────────────────────────────────────────────
    def get(self, intention_id: str) -> Optional[Intention]:
        rows = self._q("SELECT * FROM intentions WHERE id = ?", (intention_id,))
        return Intention.from_row(rows[0]) if rows else None

    def active(self, conversation_id: str, limit: int = 3) -> List[Intention]:
        """프롬프트에 주입할 후보. 우선순위 → 최신 순. `suspended` 는 **빠진다**(§6.4)."""
        return self.by_status(conversation_id, "active", limit=limit)

    def by_status(self, conversation_id: str, status: str,
                  limit: int = 20) -> List[Intention]:
        rows = self._q(
            "SELECT * FROM intentions WHERE conversation_id = ? AND status = ?"
            " ORDER BY priority DESC, updated_at DESC LIMIT ?",
            (conversation_id, status, int(limit)))
        return [Intention.from_row(r) for r in rows]

    def open_intentions(self, conversation_id: str, limit: int = 20) -> List[Intention]:
        """active + suspended. BDI 탭이 목록으로 보여 줄 것."""
        rows = self._q(
            "SELECT * FROM intentions WHERE conversation_id = ? AND status IN (?, ?)"
            " ORDER BY (status = 'active') DESC, priority DESC, updated_at DESC LIMIT ?",
            (conversation_id, OPEN_STATUSES[0], OPEN_STATUSES[1], int(limit)))
        return [Intention.from_row(r) for r in rows]

    def all_active(self, limit: int = 200) -> List[Intention]:
        """전 대화의 `active` 의도. 기동 시 고아 정리(§13.7)가 쓴다 —
        그때는 어느 cid 에 남아 있는지 모르므로 cid 스코프로는 찾을 수 없다."""
        return [Intention.from_row(r) for r in self._q(
            "SELECT * FROM intentions WHERE status = 'active'"
            " ORDER BY updated_at DESC LIMIT ?", (int(limit),))]

    def stale_active(self, min_miss_streak: int = 3,
                     older_than_hours: Optional[float] = None) -> List[Intention]:
        """Sweeper(Phase 7) 입력 — 살아 있다고 주장하지만 아무도 안 만지는 의도.

        설계서 부록 B 는 `stale_active(min_turns)` 로 적혀 있으나, 행에 턴 수 컬럼이
        없고 대신 `miss_streak` 이 그 역할을 한다. 이름을 사실에 맞춘다.
        """
        sql = ("SELECT * FROM intentions WHERE status = 'active' AND miss_streak >= ?")
        params: List[Any] = [int(min_miss_streak)]
        if older_than_hours is not None:
            cutoff = (datetime.now() - timedelta(hours=float(older_than_hours))).isoformat()
            sql += " AND COALESCE(last_advanced_at, updated_at) < ?"
            params.append(cutoff)
        return [Intention.from_row(r) for r in
                self._q(sql + " ORDER BY updated_at ASC LIMIT 100", params)]

    def events(self, intention_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._q(
            "SELECT * FROM intention_events WHERE intention_id = ?"
            " ORDER BY at DESC, id DESC LIMIT ?", (intention_id, int(limit)))]

    # ── Working memory (표만 Phase 1, 쓰는 쪽은 Phase 4) ─────────────────────
    def add_memory(self, intention_id: str, conversation_id: str, kind: str,
                   text: str, key: Optional[str] = None,
                   source_tool: Optional[str] = None) -> bool:
        """`conversation_id` 를 **반드시 받는다**(ORC-909-a). intention_id 만으로 매달면
        부모를 먼저 지웠을 때 조인 대상이 사라져 영구 고아가 된다."""
        text = (text or "").strip()
        if not (intention_id and conversation_id and text):
            return False
        try:
            with self._tx() as conn:
                seq = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM intention_memory"
                    " WHERE intention_id = ?", (intention_id,)).fetchone()[0]
                conn.execute(
                    "INSERT INTO intention_memory(intention_id, conversation_id, seq,"
                    " kind, key, text, source_tool, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (intention_id, conversation_id, int(seq), kind or "finding",
                     key, text[:1000], source_tool, _now()))
                self._evict_memory(conn, intention_id)
            return True
        except Exception as e:
            logger.error("add_memory 실패(%s): %s", intention_id, e)
            return False

    def _evict_memory(self, conn: sqlite3.Connection, intention_id: str) -> int:
        """의도당 기억 상한 (§11.6). 축출 순서가 규칙이다.

        1. `source_tool IS NULL` 인 finding — **순수 모델 주장**이다. 근거가 없으므로
           재주입되며 스스로 강화되는(환각이 사실이 되는) 경로다. 가장 먼저 버린다.
        2. 나머지 finding·breadcrumb 중 오래된 것.
        3. `kind='decision'` 은 **축출하지 않는다** — 모델이 "이건 남길 가치가 있다" 고
           고른 것이고, 그것까지 버리면 남는 게 도구 로그뿐이다.
        """
        n = conn.execute("SELECT COUNT(*) FROM intention_memory WHERE intention_id = ?",
                         (intention_id,)).fetchone()[0]
        if n <= MEMORY_CAP:
            return 0
        over = n - MEMORY_CAP
        rows = conn.execute(
            "SELECT id FROM intention_memory WHERE intention_id = ? AND kind != 'decision'"
            " ORDER BY (source_tool IS NULL AND kind = 'finding') DESC, seq ASC LIMIT ?",
            (intention_id, over)).fetchall()
        for r in rows:
            conn.execute("DELETE FROM intention_memory WHERE id = ?", (r["id"],))
        return len(rows)

    def memory(self, intention_id: str, limit: int = 6,
               kinds: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
        """최근 것부터 `limit` 개를 골라 **시간순으로** 돌려준다."""
        sql = "SELECT * FROM intention_memory WHERE intention_id = ?"
        params: List[Any] = [intention_id]
        if kinds:
            sql += " AND kind IN (%s)" % ",".join("?" * len(kinds))
            params += list(kinds)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in reversed(self._q(sql, params))]

    # ── KV 미러 (ORC-901/902/903) ────────────────────────────────────────────
    def mirror_write(self, conversation_id: str, payload: Dict[str, Any]) -> None:
        """사후 추출기가 쓰는 경로. `ConversationStateTracker.set_intention` 이 여기로
        위임한다(ORC-903) — 그래야 `intention:` 키의 writer 가 하나로 남는다.

        **활성 의도가 있으면 payload 를 버리고 `turn` 만 올린다.**

        §6.5 는 사후 추출을 KV 에, 도구 의도를 표에 두어 충돌을 없앴다고 했지만
        그건 절반이다 — ORC-902 가 그 **같은 KV 를 표의 미러로도** 쓰기 때문이다.
        둘을 그냥 두면 한 턴에 두 번 쓰인다: 도구가 `start_intention` 으로 미러를
        쓰고, 턴이 끝나며 사후 데몬이 산문으로 덮는다. 그러면 옛 UI 는 **매 턴
        번갈아 다른 의도를 보여 준다** — ORC-902 가 금지한 플래핑 그 자체다.

        해소 규칙은 하나: **표에 살아 있는 것이 있으면 표가 정본이다.** 사후 추출의
        관측값은 그때 버려지지만, 그건 이미 도구가 만든 더 정확한 의도가 있다는 뜻이라
        잃을 것이 없다. `turn` 카운터만 이어 줘 사후 체인의 턴 수가 얼어붙지 않게 한다.
        """
        try:
            with self._tx() as conn:
                live = conn.execute(
                    "SELECT id FROM intentions WHERE conversation_id = ? AND status = 'active'"
                    " AND source IN ('tool', 'manual') LIMIT 1", (conversation_id,)).fetchone()
                if live is None:
                    self._kv_set(conn, conversation_id, payload)
                    return
                cur = {}
                r = conn.execute("SELECT value FROM session_state WHERE key = ?",
                                 ("intention:%s" % conversation_id,)).fetchone()
                if r and r["value"]:
                    try:
                        cur = json.loads(r["value"]) or {}
                    except Exception:
                        cur = {}
                turn = payload.get("turn")
                if turn is not None and cur:
                    cur["turn"] = int(turn or 0)
                    self._kv_set(conn, conversation_id, cur)
        except Exception as e:
            logger.error("intention 미러 쓰기 실패(%s): %s", conversation_id, e)

    def mirror_read(self, conversation_id: str) -> Dict[str, Any]:
        rows = self._q("SELECT value FROM session_state WHERE key = ?",
                       ("intention:%s" % conversation_id,))
        if not rows or not rows[0]["value"]:
            return {}
        try:
            return json.loads(rows[0]["value"]) or {}
        except Exception:
            return {}

    def _kv_set(self, conn: sqlite3.Connection, cid: str, payload: Dict[str, Any]) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO session_state(key, value, updated_at) VALUES(?,?,?)",
            ("intention:%s" % cid, json.dumps(payload, ensure_ascii=False), _now()))

    def _refresh_mirror(self, conn: sqlite3.Connection, cid: str) -> None:
        """ORC-902. 최우선 `active` → 없으면 최근 `completed`(접두사) → **없으면 그대로 둔다.**

        마지막 항이 규칙의 핵심이다. 의도가 전부 닫혔다고 KV 를 비우면 탭이
        값↔빈칸 사이를 오가고, 그건 사용자 눈에 버그다(플래핑 금지).
        """
        row = conn.execute(
            "SELECT * FROM intentions WHERE conversation_id = ? AND status = 'active'"
            " ORDER BY priority DESC, updated_at DESC LIMIT 1", (cid,)).fetchone()
        prefix = ""
        if row is None:
            row = conn.execute(
                "SELECT * FROM intentions WHERE conversation_id = ? AND status = 'completed'"
                " ORDER BY closed_at DESC, updated_at DESC LIMIT 1", (cid,)).fetchone()
            prefix = "(완료) "
        if row is None:
            return                                   # 이전 값 유지 — 플래핑 금지

        it = Intention.from_row(row)
        prev = {}
        try:
            r = conn.execute("SELECT value FROM session_state WHERE key = ?",
                             ("intention:%s" % cid,)).fetchone()
            if r and r["value"]:
                prev = json.loads(r["value"]) or {}
        except Exception:
            prev = {}

        # `turn` 은 사후 추출기가 증가시키며 읽는 카운터다. 미러가 떨어뜨리면
        # 다음 턴에 0 부터 다시 세기 시작한다 — 값을 이어받는다.
        payload = {
            "action": prefix + it.goal,              # ORC-901: 이 키 이름은 영원하다
            "reason": it.reason or prev.get("reason", ""),
            "proactive": bool(it.proactive),
            "updated_at": it.updated_at or _now(),
            "turn": int(prev.get("turn") or 0),
            # 아래는 **추가**분 — 옛 UI 는 모르는 키라 무시하고 지나간다.
            "intention_id": it.id,
            "status": it.status,
            "source": it.source,
        }
        self._kv_set(conn, cid, payload)

    # ── 삭제 (ORC-909) ───────────────────────────────────────────────────────
    def delete_conversation(self, conversation_id: str) -> Dict[str, int]:
        """이 저장소가 소유한 것 전부를 **자식 → 부모 순서로** 지운다.

        순서가 중요하다. 부모(`intentions`)를 먼저 지우면 자식 행의 `intention_id` 가
        가리킬 곳이 없어져 영구 고아가 된다 — 그래서 자식에 `conversation_id` 를 둔
        것이고(ORC-909-a), 그래도 순서는 지킨다.

        `intention:` KV 도 여기서 지운다 — 그 키의 writer 는 이 클래스뿐이다(ORC-903).
        """
        out = {"memory": 0, "events": 0, "intentions": 0, "kv": 0}
        if not conversation_id:
            return out
        try:
            with self._tx() as conn:
                out["memory"] = conn.execute(
                    "DELETE FROM intention_memory WHERE conversation_id = ?",
                    (conversation_id,)).rowcount
                out["events"] = conn.execute(
                    "DELETE FROM intention_events WHERE conversation_id = ?",
                    (conversation_id,)).rowcount
                out["intentions"] = conn.execute(
                    "DELETE FROM intentions WHERE conversation_id = ?",
                    (conversation_id,)).rowcount
                out["kv"] = conn.execute(
                    "DELETE FROM session_state WHERE key = ?",
                    ("intention:%s" % conversation_id,)).rowcount
        except Exception as e:
            logger.error("intention 삭제 실패(%s): %s", conversation_id, e, exc_info=True)
        return out

    def close_legacy(self) -> int:
        """백필된 `legacy` 의도를 **한 번에** 닫는다 (§6.5).

        나이로 재지 않는 이유: legacy 행은 정의상 옛 `intention:` KV(사후 추출의 산문
        한 줄)의 스냅샷이라 **구조적으로 아무 일도 일어날 수 없다.** 프롬프트에 주입되지
        않고(§6.4 suspended), 재개 목록에도 안 뜨고(ORC-312-c 가 source 로 거른다),
        진전을 기록할 주체도 없다. 7일을 기다려도 사용자가 할 수 있는 일이 0 이므로,
        유예는 지연일 뿐이고 기기마다 다른 결과만 만든다.

        실측: I-0001~4 가 7/30~8/9 에 만들어져 그대로 남아 BDI 탭 의도 목록을 채우고
        있었다. 재백필로 되살아나지 않는다 — `_backfill_legacy` 는 `migrate()` 안에서만
        돌고 `migrate()` 는 `user_version` 게이트라 이미 소비됐다.

        기억은 지워지지 않는다 — legacy 행은 애초에 기억이 없고, `dropped` 전이의
        기억 삭제(§11.3)는 그 사실 위에서 무해하다.
        """
        rows = self._q("SELECT id FROM intentions WHERE source = 'legacy'"
                       " AND status IN (?, ?)", OPEN_STATUSES)
        n = 0
        for r in rows:
            if self.transition(r["id"], "dropped", "legacy_cleanup", "system",
                               detail="마이그레이션 백필 잔해 정리 — 재개·진전이 불가능한 스냅샷"):
                n += 1
        if n:
            logger.info("legacy 백필 의도 %d건을 dropped 로 정리", n)
        return n

    def expire_stale_suspended(self, older_than_days: int = 30) -> int:
        """오래 방치된 `tool` 출처 suspended 를 닫는다 — 설계서 §6.3 `suspended → dropped(stale)`.

        **`drop_after` 규칙은 전이표에만 있고 구현이 없었다.** 그래서 `suspended` 를 닫는
        주체가 아무도 없었고(sweeper 는 `active` 만 훑는다), `purge_old_dropped` 의 입력
        집합이 사실상 비어 있었다 — 90일 정리가 도는데 지울 것이 안 생기는 구조였다.

        **나이 키는 `updated_at` 이다.** `COALESCE(last_advanced_at, created_at)` 은
        안 된다: `last_advanced_at` 은 `advance_intention` 에서만 기록돼 실DB 7행 중
        6행이 NULL 이고, 그러면 나이가 `created_at` 으로 붕괴해 **재개된 의도까지
        늙은 것으로 친다.** `updated_at` 은 전이·`touch` 마다 갱신되므로 "마지막으로
        무언가 일어난 시각" 에 가장 가깝다. `_reset_orphan_runs` 가 이걸 매 기동
        갱신하지 않는지도 확인했다 — 그쪽은 `all_active()`(status='active')만 돈다.

        `manual` 은 제외한다. 사람이 BDI 탭에서 직접 넣은 것을 시스템이 조용히 닫으면
        §6.4 가 약속한 "사용자에게는 사라지지 않는다" 를 깬다.
        `legacy`/`posthoc` 은 `close_legacy` 와 §6.5 가 따로 다룬다.
        """
        cutoff = (datetime.now() - timedelta(days=int(older_than_days))).isoformat()
        rows = self._q(
            "SELECT id FROM intentions WHERE status = 'suspended' AND source = 'tool'"
            " AND updated_at < ?", (cutoff,))
        n = 0
        for r in rows:
            if self.transition(r["id"], "dropped", "stale", "system",
                               detail="%d일 넘게 진전이 없어 자동으로 닫음" % older_than_days):
                n += 1
        if n:
            logger.info("%d일 이상 방치된 suspended 의도 %d건을 dropped 로 정리",
                        older_than_days, n)
        return n

    def purge_old_dropped(self, older_than_days: int = 90) -> int:
        """오래 전에 **사용자가 그만두게 한** 의도를 지운다.

        ⚠ ORC-104 는 "행을 삭제하지 않는다 — 종료는 상태 전이로만" 이라고 못박는다.
        여기는 그 규칙의 좁은 예외이고, 넷을 지켜 예외로 남긴다:

          1. `dropped` **만**. `completed`/`failed` 는 시스템이 실제로 한 일의 기록이라
             남긴다 — 그것까지 지우면 §15.3 판정 주체 분포가 시간이 지나며 거짓말을 한다.
          2. 열린 것(`active`/`suspended`)은 절대 건드리지 않는다.
          3. 기본 90일. 진행 중 작업의 수명보다 훨씬 길다.
          4. 자식(기억·이벤트)을 **자식 → 부모 순서로** 함께 지운다(ORC-909).

        `dropped` 의 기억은 전이 시점에 이미 지워졌다(§11.3). 여기서 지우는 것은
        남은 껍데기와 감사 로그다.
        """
        cutoff = (datetime.now() - timedelta(days=int(older_than_days))).isoformat()
        try:
            with self._tx() as conn:
                ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM intentions WHERE status = 'dropped'"
                    " AND COALESCE(closed_at, updated_at) < ?", (cutoff,))]
                if not ids:
                    return 0
                marks = ",".join("?" * len(ids))
                conn.execute("DELETE FROM intention_memory WHERE intention_id IN (%s)" % marks, ids)
                conn.execute("DELETE FROM intention_events WHERE intention_id IN (%s)" % marks, ids)
                conn.execute("DELETE FROM intentions WHERE id IN (%s)" % marks, ids)
            logger.info("오래된 dropped 의도 %d건 정리(%d일 경과)", len(ids), older_than_days)
            return len(ids)
        except Exception as e:
            logger.error("dropped 정리 실패: %s", e)
            return 0

    # ── 진단 ─────────────────────────────────────────────────────────────────
    def metrics(self) -> Dict[str, Any]:
        """§15.3 지표. **감추지 않는다**(ORC-704) — 믿기 전에 잰다.

        전부 `intentions` + `intention_events` 에서 나온다. 별도 계측 저장소를 두지
        않는 이유: 두 곳이 되면 반드시 어긋나고, 어긋난 지표는 없느니만 못하다.
        """
        try:
            by_status = {r["status"]: r["n"] for r in self._q(
                "SELECT status, COUNT(*) AS n FROM intentions GROUP BY status")}
            total = sum(by_status.values())
            closed = sum(by_status.get(s, 0) for s in CLOSED_STATUSES)

            # **완료 판정 주체 분포** — 어느 경로가 실제로 일하는가.
            # sweeper 비중이 절반을 넘으면 §7.4 의 백스톱 가정이 틀린 것이다.
            closers = {r["trigger"] or "?": r["n"] for r in self._q(
                "SELECT trigger, COUNT(*) AS n FROM intention_events"
                " WHERE to_status = 'completed' GROUP BY trigger")}
            n_close = sum(closers.values())

            drop_reasons = {r["status_reason"] or "?": r["n"] for r in self._q(
                "SELECT status_reason, COUNT(*) AS n FROM intentions"
                " WHERE status = 'dropped' GROUP BY status_reason LIMIT 20")}

            unresolved = {}
            for r in self._q("SELECT detail, COUNT(*) AS n FROM intention_events"
                             " WHERE detail LIKE 'capability_unresolved:%' GROUP BY detail"):
                unresolved[r["detail"].split(":", 1)[1]] = r["n"]

            agg = self._q("SELECT COALESCE(SUM(replan_count),0) AS rp,"
                          " COALESCE(SUM(suspicious_advance),0) AS sa,"
                          " COALESCE(MAX(replan_count),0) AS rp_max FROM intentions")[0]
            n_created = self._q("SELECT COUNT(*) AS n FROM intention_events"
                                " WHERE from_status IS NULL")[0]["n"]
            n_resume = self._q("SELECT COUNT(*) AS n FROM intention_events"
                               " WHERE to_status = 'active' AND from_status = 'suspended'")[0]["n"]
            n_reopen = self._q("SELECT COUNT(*) AS n FROM intention_events"
                               " WHERE trigger = 'sweeper_reopen'")[0]["n"]

            return {
                "total": total,
                "by_status": by_status,
                "completion_rate": (round(by_status.get("completed", 0) / closed, 3)
                                    if closed else None),
                "failure_rate": (round(by_status.get("failed", 0) / closed, 3)
                                 if closed else None),
                # 어느 경로가 닫았나 — tool / agent / rule(done_signals) / sweeper
                "closed_by": closers,
                "sweeper_share": (round(closers.get("sweeper", 0) / n_close, 3)
                                  if n_close else None),
                "drop_reasons": drop_reasons,
                "capability_unresolved": unresolved,
                "created": n_created,
                "resumed": n_resume,
                "sweeper_reopened": n_reopen,          # 복구 창이 실제로 쓰였나 = 오판 신호
                "replan_total": agg["rp"], "replan_max": agg["rp_max"],
                "suspicious_advance_total": agg["sa"],
                "ghost_active": len(self.stale_active(min_miss_streak=0,
                                                      older_than_hours=24)),
            }
        except Exception as e:
            logger.debug("metrics 실패: %s", e)
            return {}

    def stats(self) -> Dict[str, Any]:
        """탭·로그용 요약. 실패해도 빈 dict — 진단이 앱을 죽이면 안 된다."""
        try:
            by_status = {r["status"]: r["n"] for r in self._q(
                "SELECT status, COUNT(*) AS n FROM intentions GROUP BY status")}
            return {
                "schema_version": self._user_version(),
                "wal": self.wal_enabled,
                "by_status": by_status,
                "total": sum(by_status.values()),
                "memory_rows": self._q("SELECT COUNT(*) AS n FROM intention_memory")[0]["n"],
                "event_rows": self._q("SELECT COUNT(*) AS n FROM intention_events")[0]["n"],
            }
        except Exception:
            return {}


def _parse_ts(ts: str, after: datetime) -> bool:
    """`ts` 가 `after` 보다 최근인가. 못 읽는 값은 **오래된 것으로 본다** —
    판단이 안 서면 의도를 되살리지 않는 쪽이 안전하다(유령 의도 방지)."""
    if not ts:
        return False
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "")) >= after
    except Exception:
        return False
