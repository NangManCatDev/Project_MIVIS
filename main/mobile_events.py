# -*- coding: utf-8 -*-
"""활동 이벤트 — PC 가 발행하고 폰이 읽어 가는 **하나뿐인** 기록.

왜 별도 알림함을 만들지 않는가
------------------------------
설계서 F-4 가 못 박았다: 활동 피드는 "Android 알림 셰이드와 **동일한 데이터**"다.
알림은 이 표의 **표현**일 뿐이고 정본은 여기다. 알림함을 따로 두면 두 곳의 읽음 상태가
갈라지고, "폰에서 지웠는데 앱에는 남아 있음"이 시작된다 — 그 순간 피드는 못 믿을 목록이 된다.

왜 SQLite 인가 (메모리 큐가 아니라)
-----------------------------------
껐다 켜면 사라지는 목록은 피드가 아니라 토스트다. "어제 온 알림"을 못 보면 이 화면은
존재할 이유가 없다. 그래서 프로세스 수명과 무관한 파일에 남긴다
(`state_dir()/mobile_events.db` — 상태 파일은 전부 state_paths 아래라는 규칙을 따른다).

무엇을 나누고 무엇을 합쳤는가
-----------------------------
    저장소(MobileEventStore) ↔ 라우트(register)  → 나눈다.
        게이트웨이 없이도 본체가 publish 할 수 있어야 한다. 폰이 안 붙어 있는 동안
        생긴 일이야말로 나중에 봐야 할 일이다.
    발행(publish) ↔ 푸시(subscribe)              → 나눈다.
        FCM 은 best-effort 다. 푸시가 죽었다고 기록까지 사라지면 안 된다(⚠ 아래).
    이벤트 표는 하나                              → 합친다.
        분류별로 표를 나누면 "전체" 목록이 매번 4연타가 되고, 미읽음 셈이 분류 수만큼
        틀릴 자리가 생긴다. 분류는 컬럼 하나면 된다.

모르는 값을 받지 않는 이유
--------------------------
분류 색 매핑(F-4)과 액션 처리(F-6)는 **클라이언트에 있다**. 모르는 분류가 오면 폰은
무채색으로 그리고, 모르는 action 은 버튼을 눌러도 아무 일이 안 일어난다 — 둘 다
'에러'가 아니라 '조용히 이상함'이다. 그래서 저장 단계에서 거절한다.

증분 인출은 '시각'이 아니라 '삽입 순번(seq)'으로 한다
------------------------------------------------------
`?since=<시각>` 하나뿐이던 시절엔 **과거 시각을 달고 뒤늦게 들어온 이벤트가 영영
빠졌다**. 시각은 발행 순서를 보장하지 않는다 — `epoch > <폰이 본 마지막 ts>` 는 그
뒤에 삽입됐어도 시각이 옛것이면 걸러 버린다. 실제로 그런 이벤트가 흔하다: §7.2 의
일정/Google Tasks(예정 시각이 과거), 한참 뒤에 끝나서 시작 시각으로 발행되는 작업,
NTP 되감김. 그래서 커서는 단조 증가하는 `seq`(AUTOINCREMENT — 지운 자리도 다시 쓰지
않는다)로 잡고, 목록 응답 봉투에 `cursor` 를 실어 폰이 그 값을 그대로 되돌려주게 한다
(`GET /v1/events?cursor=<n>`).
`ts` 는 화면 표시용으로 그대로 남고, `?since=<시각>` 도 옛 클라이언트를 위해 남겨
두지만 **위 누락을 그대로 안고 있다**(⚠ 새 코드는 cursor 를 써라).
§7.2 레코드 모양은 건드리지 않았다 — cursor 는 레코드가 아니라 **응답 봉투**에 실린다.

⚠ 폰(v9)의 `call:` 분기가 서버 계약과 어긋나 있다
--------------------------------------------------
서버는 §7.2 규약대로 `call:<utteranceId>` 를 요구한다(맨 `call` 은 거절 — F-6 이
"빈 세션을 열지 않고 pending utterance 부터"를 못 박았으므로 id 없는 버튼은 지킬 수
없는 약속이다). 그런데 프로토타입 `mivis_mobile_v9.html:910` 은
`else if(a==='call')` **완전일치**라서, 규약대로 온 `call:u_1` 이 어느 분기에도 안
걸린다 — 버튼을 눌러도 조용히 아무 일이 없다(v9 자체 더미 데이터는 맨 `call` 을 써서
프로토타입 안에서는 안 드러난다).
고칠 쪽은 **앱**이다: `a.startsWith('call:')` 로 받아 `a.slice(5)` 를 딥링크
utteranceId 로 넘겨야 한다(`job:` 은 이미 그렇게 되어 있다 — 909행).
서버를 v9 에 맞추면 설계서가 진다. 여기는 그대로 둔다.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

# ⚠ 모듈 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 해석한다.
# 함수 안에서 import 하면 `Request` 를 못 찾아 경로 인자를 쿼리 파라미터로 오인하고,
# 이 모듈의 모든 엔드포인트가 422 로 죽는다(mobile_gateway.py 에서 실제로 겪은 사고다).
from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

__all__ = ["MobileEventStore", "register", "CATS", "DB_NAME"]

DB_NAME = "mobile_events.db"

# 설계서 F-4 의 분류 넷. 색 매핑이 클라이언트에 있으므로 여기가 곧 계약이다.
CATS = ("대화", "작업", "일정", "시스템")

# §7.2 action 규약. 접두사형은 뒤에 반드시 id 가 붙어야 한다.
BARE_ACTIONS = ("text", "renew", "dismiss")
PREFIX_ACTIONS = ("job:", "call:")

# 알림 하나에 붙일 수 있는 버튼 수. Android 는 3개까지만 보여 준다 —
# 4번째는 폰에서 **조용히 사라지므로** 저장 단계에서 거절하는 편이 정직하다.
MAX_ACTS = 3

DEFAULT_LIMIT = 200
MAX_LIMIT = 1000

# 보관 상한. 피드는 무한 스크롤이 아니라 "요 며칠"이고, 원본(작업 결과·대화)은 전부
# PC 에 따로 있다. 상한 없이 두면 몇 년 뒤 이 파일이 문제가 된다.
MAX_EVENTS = 1000

# /v1/events/state 가 한 번에 대조할 수 있는 id 수.
# ⚠ SQLite 의 기본 바인딩 변수 상한(999)이 진짜 이유다. 넘으면 IN (?) 절이 터진다.
MAX_STATE_IDS = 500


# ─── 값 검증 ────────────────────────────────────────────────────────────────
def _parse_ts(value: Any) -> datetime:
    """ISO8601 → **오프셋이 있는** datetime.

    폰은 이 값으로 "22분 전"을 계산한다. 오프셋이 없으면 폰은 그걸 UTC 로 읽고
    9시간 전 일을 방금 일어난 것처럼 그린다 — 그래서 순진한(naive) 시각은
    이 PC 의 지역 오프셋을 붙여서 받아들인다.
    """
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value or "").strip()
        if not s:
            raise ValueError("빈 ts")
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"        # fromisoformat 은 옛 파이썬에서 Z 를 못 읽는다
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            # ⚠ 쿼리스트링에서 '+' 는 **공백으로 디코드된다**. 폰이 우리가 준 ts 를
            # 그대로 `?since=…+09:00` 에 붙이면 여기엔 `…  09:00` 으로 도착한다.
            # 클라이언트 실수가 아니라 URL 규칙이라, 실패했을 때만 되돌려 본다
            # (정상 파싱을 먼저 시도하므로 `2026-08-19 18:26` 같은 값은 건드리지 않는다).
            try:
                dt = datetime.fromisoformat(re.sub(r"\s(\d{2}:?\d{2})$", r"+\1", s))
            except ValueError:
                raise ValueError("ts 가 ISO8601 이 아님: %r" % value)
    if dt.tzinfo is None:
        # ⚠ naive → 지역시각 변환은 OS 의 시간대 API 를 탄다. Windows 는 1970 이전
        # (그리고 아주 먼 미래) 시각에 대해 ValueError 가 아니라 **OSError(EINVAL)** 를
        # 던진다 — `datetime(1970,1,1).astimezone()` 로 실측했다. ValueError 만 잡던
        # 라우트가 그대로 뚫려 `GET /v1/events?since=1970-01-01T00:00:00` 이 500 이
        # 됐다(잘못된 쿼리는 400 이어야 한다). 그래서 여기서 막고, 실패하면 '지금'의
        # 지역 오프셋을 붙여 준다: 이 함수 밖으로 OSError 를 내보내지 않는 것이 계약이다.
        try:
            dt = dt.astimezone()         # 지역 오프셋 부착
        except (OSError, OverflowError, ValueError):
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return dt


def _check_action(action: str) -> str:
    """§7.2 action 규약. 모르는 값은 여기서 막는다.

    ⚠ 맨 `call` 은 거절한다. 프로토타입(v9)은 `call` 하나만 보내지만, 설계서 F-6 이
    "`통화` 액션은 빈 세션을 열지 않고 pending utterance 부터 재생한다"고 못 박았다.
    utteranceId 없는 `call` 은 그 약속을 지킬 수 없는 버튼이다.

    ⚠ 그래서 지금 v9 클라이언트와는 아귀가 안 맞는다: `mivis_mobile_v9.html:910` 이
    `a==='call'` 완전일치라 `call:u_1` 이 어느 분기에도 안 걸린다. 서버는 계약대로
    두고 앱이 `startsWith('call:')` 로 고쳐야 한다(모듈 도크스트링 참고).
    """
    a = str(action or "").strip()
    if a in BARE_ACTIONS:
        return a
    for p in PREFIX_ACTIONS:
        if a.startswith(p):
            if not a[len(p):].strip():
                raise ValueError("action '%s' 에 id 가 없음 (예: %s<id>)" % (a, p))
            return a
    raise ValueError("모르는 action: %r (허용: %s, %s)"
                     % (action, "/".join(BARE_ACTIONS),
                        "/".join(p + "<id>" for p in PREFIX_ACTIONS)))


def _norm_acts(acts: Any) -> List[Dict[str, str]]:
    """버튼 목록을 §7.2 형태(dict)로 정규화한다.

    들어오는 건 너그럽게, 나가는 건 한 가지로. v9 프로토타입이 `[label, kind, action]`
    배열을 쓰기 때문에 그 형태도 받아 준다 — 프로토타입을 보고 옮겨 적는 사람이
    반드시 한 번은 그렇게 쓴다. 저장은 언제나 dict 다.
    """
    if acts is None:
        return []
    if isinstance(acts, dict):
        acts = [acts]                    # 버튼 하나짜리가 흔하다
    if not isinstance(acts, (list, tuple)):
        raise ValueError("acts 는 목록이어야 함: %r" % (acts,))
    if len(acts) > MAX_ACTS:
        raise ValueError("버튼이 %d개 — 알림에는 %d개까지만 보인다(나머지는 폰에서 사라진다)"
                         % (len(acts), MAX_ACTS))

    out: List[Dict[str, str]] = []
    for a in acts:
        if isinstance(a, dict):
            label, kind, action = a.get("label"), a.get("kind", ""), a.get("action")
        elif isinstance(a, (list, tuple)) and len(a) == 3:
            label, kind, action = a
        else:
            raise ValueError("액션 형식이 아님: %r ({label,kind,action} 또는 3칸 배열)" % (a,))

        label = str(label or "").strip()
        if not label:
            raise ValueError("글자 없는 버튼은 눌리지 않는다(label 필요)")
        kind = str(kind or "").strip()
        if kind not in ("", "prim"):
            # kind 는 폰에서 CSS 클래스로 쓰인다 — 모르는 값은 예외가 아니라
            # '스타일이 안 먹은 버튼'이 되어 조용히 이상해진다.
            raise ValueError("kind 는 'prim' 또는 빈 문자열: %r" % (kind,))
        out.append({"label": label, "kind": kind, "action": _check_action(action)})
    return out


def _record(row: sqlite3.Row) -> Dict[str, Any]:
    """DB 행 → §7.2 레코드."""
    try:
        acts = json.loads(row["acts"] or "[]")
    except Exception:
        # acts 가 깨졌다고 이벤트를 통째로 숨기지 않는다 — 버튼 없는 알림이
        # 없는 알림보다 낫다.
        logger.warning("이벤트 acts 파손(id=%s) — 버튼 없이 내보낸다", row["id"])
        acts = []
    return _shape(row["id"], row["cat"], row["ts"], bool(row["unread"]),
                  row["title"], row["sub"] or "", acts)


def _shape(eid: str, cat: str, ts: str, unread: bool, title: str, sub: str,
           acts: List[Dict[str, str]]) -> Dict[str, Any]:
    """§7.2 레코드 한 개. 발행 직후와 DB 에서 읽은 뒤가 **같은 모양**이어야 해서 한 곳.

    ⚠ acts 가 비면 키를 아예 뺀다. §7.2 예시와 v9 의 일정 이벤트에는 acts 키가 없고,
    v9 렌더가 `e.acts ? … : ''` 라 **빈 배열은 truthy** 다 — `[]` 를 실어 보내면
    카드마다 버튼 하나 없는 빈 줄이 붙는다(예외도 경고도 없이 화면만 이상해진다).
    """
    rec: Dict[str, Any] = {"id": eid, "cat": cat, "ts": ts, "unread": unread,
                           "title": title, "sub": sub}
    if acts:
        rec["acts"] = acts
    return rec


# ─── 저장소 ─────────────────────────────────────────────────────────────────
class MobileEventStore:
    """`mobile_events` 한 표의 유일한 소유자.

    스레드
    ------
    라우트는 uvicorn 스레드에서, `publish` 는 MIVIS 본체 스레드에서 온다.
    ⚠ 커넥션을 스레드끼리 나눠 쓰지 않는다 — sqlite3 커넥션은 그렇게 쓰라고 만든 물건이
    아니고, 이 저장소에서 `check_same_thread=False` 로 한 개를 돌려 쓰다가는 남의
    트랜잭션에 얹히는 사고가 난다. 대신 `threading.local()` 로 스레드마다 하나씩 연다.
    쓰기는 `_lock` 으로 이 프로세스 안에서 줄 세우고, 다른 프로세스와는 busy_timeout 으로 버틴다.

    (커넥션을 만들 때 `check_same_thread=False` 를 주는 건 공유하려는 게 아니라
     `close()` 가 한 자리에서 전부 닫을 수 있게 하려는 것이다.)
    """

    def __init__(self, db_path: Any, *, max_events: int = MAX_EVENTS,
                 timeout: float = 10.0):
        self.db_path = Path(db_path)
        self.max_events = int(max_events)
        self._timeout = float(timeout)
        self._local = threading.local()
        # (만든 스레드, 연결). 스레드가 죽으면 다음 연결을 만들 때 닫는다 — anyio 워커는 10초
        # 놀면 없어졌다 다시 생겨서, 닫지 않으면 연결과 WAL 핸들이 계속 쌓였다(감사).
        self._conns: List[tuple] = []
        self._lock = threading.RLock()
        self._subs: List[Callable[[Dict[str, Any]], None]] = []
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning("이벤트 DB 폴더 생성 실패(%s): %s", self.db_path.parent, e)
        self._init_db()

    # ── 연결 ────────────────────────────────────────────────────────────────
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False,
                                   timeout=self._timeout, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = %d" % int(self._timeout * 1000))
            try:
                # WAL 은 DB 파일에 눌러붙는 설정이라 한 번만 먹으면 된다. 못 켜도 그냥 간다.
                conn.execute("PRAGMA journal_mode = WAL")
            except Exception as e:
                logger.debug("이벤트 DB WAL 전환 실패(무시): %s", e)
            self._local.conn = conn
            with self._lock:
                alive = []
                for owner, c in self._conns:
                    if owner.is_alive():
                        alive.append((owner, c))
                    else:
                        try:
                            c.close()
                        except Exception:
                            pass
                alive.append((threading.current_thread(), conn))
                self._conns = alive
        return conn

    def _init_db(self) -> None:
        conn = self._conn()
        with self._lock:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS mobile_events (
                    seq    INTEGER PRIMARY KEY AUTOINCREMENT,
                    id     TEXT    NOT NULL UNIQUE,
                    cat    TEXT    NOT NULL,
                    ts     TEXT    NOT NULL,
                    epoch  REAL    NOT NULL,
                    unread INTEGER NOT NULL DEFAULT 1,
                    title  TEXT    NOT NULL,
                    sub    TEXT    NOT NULL DEFAULT '',
                    acts   TEXT    NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS idx_mev_epoch ON mobile_events(epoch DESC, seq DESC);
                CREATE INDEX IF NOT EXISTS idx_mev_cat   ON mobile_events(cat, epoch DESC);
                CREATE INDEX IF NOT EXISTS idx_mev_unread ON mobile_events(unread);
            """)

    def close(self) -> None:
        """열어 둔 커넥션을 전부 닫는다(테스트·종료용)."""
        with self._lock:
            for _owner, c in self._conns:
                try:
                    c.close()
                except Exception:
                    pass
            self._conns = []
        self._local = threading.local()

    # ── 발행 ────────────────────────────────────────────────────────────────
    def publish(self, cat: str, title: str, sub: str = "",
                acts: Any = None, ts: Any = None) -> Dict[str, Any]:
        """새 이벤트 하나. 저장된 §7.2 레코드를 돌려준다.

        ⚠ 값이 규약에 안 맞으면 **ValueError 를 던진다**(조용히 고쳐서 저장하지 않는다).
        모르는 분류·모르는 action 은 폰에서 무채색 카드나 먹통 버튼이 되는데, 그건
        여기서 막지 않으면 아무도 못 찾는 종류의 고장이다. 예외를 못 견디는 호출부는
        `try_publish()` 를 쓴다.
        """
        cat = str(cat or "").strip()
        if cat not in CATS:
            raise ValueError("모르는 분류: %r (허용: %s)" % (cat, "/".join(CATS)))
        title = str(title or "").strip()
        if not title:
            raise ValueError("제목 없는 이벤트는 알림으로 쓸 수 없다")
        sub = str(sub or "")
        acts_n = _norm_acts(acts)

        dt = _parse_ts(ts) if ts is not None else datetime.now().astimezone()
        # ts 는 초까지만 내보낸다(§7.2 예시 형식). 대신 정렬·since 비교에 쓰는 epoch 은
        # ⚠ 원래 정밀도를 유지한다 — 둘 다 초로 깎으면 같은 초에 발행된 두 이벤트의
        # epoch 이 같아지고, `since=<마지막 ts>` 로 물어본 폰이 그중 나중 것을
        # **영영 못 받는다**. 지금 형태에서 생길 수 있는 최악은 같은 초 이벤트가 한 번
        # 더 오는 것뿐이고, 폰은 id 로 걸러낸다. 누락보다 중복이 낫다.
        epoch = dt.timestamp()
        ts_s = dt.replace(microsecond=0).isoformat()

        # id 는 순번(e1, e2…)이 아니라 uuid 다 — FCM 페이로드(§7.3)와 딥링크가 이 값을
        # 들고 다니므로, 재시작이나 정리 뒤에 같은 번호가 다시 나오면 옛 알림이
        # 엉뚱한 이벤트를 연다.
        eid = "e" + uuid.uuid4().hex[:12]
        rec = _shape(eid, cat, ts_s, True, title, sub, acts_n)

        conn = self._conn()
        with self._lock:
            cur = conn.execute(
                "INSERT INTO mobile_events (id, cat, ts, epoch, unread, title, sub, acts)"
                " VALUES (?,?,?,?,1,?,?,?)",
                (eid, cat, ts_s, epoch, title, sub,
                 json.dumps(acts_n, ensure_ascii=False)))
            seq = int(cur.lastrowid or 0)
            self._trim()
            # ⚠ 방금 넣은 행이 `_trim()` 에 바로 쓸려 나갈 수 있다. 보관 상한이 찬 상태에서
            # **과거 시각**으로 발행하면 이 행이 곧 가장 오래된 행이라 그 자리에서 지워진다.
            # 예전엔 그래도 성공을 돌려주고 구독자(=FCM)까지 깨웠다 — 폰이 웨이크를 받고
            # `GET /v1/events/{id}` 를 하면 404 다. "알림은 왔는데 열면 없는 항목"은
            # 사용자가 원인을 짐작할 수 없는 고장이라, 지워졌으면 실패로 말한다.
            kept = conn.execute("SELECT 1 FROM mobile_events WHERE seq = ?",
                                (seq,)).fetchone() is not None
        if not kept:
            raise ValueError(
                "보관 상한(%d건)보다 오래된 이벤트라 저장되자마자 정리됐다 "
                "(ts=%s) — 발행하지 않은 것으로 친다" % (self.max_events, ts_s))

        self._notify(rec)
        return rec

    def try_publish(self, *args, **kwargs) -> Dict[str, Any]:
        """예외를 못 견디는 호출부(도구 실행·백그라운드 스레드)용 감싸개.

        실패를 성공처럼 만들지 않는다 — 못 하면 `{"ok": False, "error": …}` 로 말한다.
        """
        try:
            return {"ok": True, "event": self.publish(*args, **kwargs)}
        except Exception as e:
            logger.warning("이벤트 발행 거절: %s", e)
            return {"ok": False, "error": str(e)}

    def _trim(self) -> None:
        """상한을 넘으면 오래된 것부터 버린다. **호출자가 _lock 을 쥐고 있어야 한다.**"""
        conn = self._conn()
        total = conn.execute("SELECT COUNT(*) FROM mobile_events").fetchone()[0]
        if total <= self.max_events:
            return
        old = conn.execute(
            "SELECT seq, unread FROM mobile_events"
            " ORDER BY epoch DESC, seq DESC LIMIT -1 OFFSET ?",
            (self.max_events,)).fetchall()
        unread_lost = sum(1 for r in old if r["unread"])
        conn.executemany("DELETE FROM mobile_events WHERE seq = ?",
                         [(r["seq"],) for r in old])
        if unread_lost:
            # 안 읽은 게 밀려날 정도면 상한이 문제가 아니라 발행이 문제다.
            logger.warning("이벤트 정리로 미읽음 %d건이 사라졌다(총 %d건, 상한 %d) — "
                           "발행량을 의심할 것", unread_lost, total, self.max_events)
        else:
            logger.info("오래된 이벤트 %d건 정리(상한 %d)", len(old), self.max_events)

    # ── 구독(푸시가 붙는 자리) ──────────────────────────────────────────────
    def subscribe(self, fn: Callable[[Dict[str, Any]], None]) -> Callable[[], None]:
        """새 이벤트가 생기면 부를 콜백. 떼는 함수를 돌려준다."""
        with self._lock:
            self._subs.append(fn)

        def _off():
            with self._lock:
                try:
                    self._subs.remove(fn)
                except ValueError:
                    pass
        return _off

    def _notify(self, rec: Dict[str, Any]) -> None:
        """⚠ 콜백에서 예외가 나도 publish 는 성공이다.

        푸시(FCM)는 best-effort 다 — 구글이 안 받아 준다고 **기록이 사라지면** 폰이
        나중에 접속했을 때도 그 일은 없던 일이 된다. 그리고 콜백은 _lock 밖에서 부른다:
        푸시 모듈이 콜백 안에서 unread_count() 같은 걸 부르면 자기 자신을 기다리게 된다.
        """
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                # ⚠ `dict(rec)` 는 얕은 복사라 **acts 리스트는 원본과 같은 물건**이었다.
                # 첫 구독자가 acts 에 뭘 붙이거나 지우면 publish 의 반환값과 다음
                # 구독자가 함께 오염된다(푸시 모듈이 acts 를 만지기 시작하는 순간 터진다).
                # 사본을 주는 목적 자체가 그걸 막는 것이므로 깊은 복사여야 한다.
                fn(copy.deepcopy(rec))
            except Exception as e:
                logger.warning("이벤트 구독자 실패(무시하고 기록은 남긴다): %s", e,
                               exc_info=True)

    # ── 조회 ────────────────────────────────────────────────────────────────
    def get(self, event_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn().execute(
            "SELECT * FROM mobile_events WHERE id = ?", (str(event_id),)).fetchone()
        return _record(row) if row else None

    def _limit(self, limit: Any) -> int:
        """쿼리 한 줄이 표를 통째로 끌고 오지 않게 죈다.

        ⚠ 예전엔 `max(1, …)` 이라 `limit=0` 과 `limit=-1` 이 **1건을 돌려줬다.**
        0건을 물었는데 1건이 오면, "새 게 있나"만 찔러 보려던 폰이 매번 한 건을 다시
        받아 그리고, 0 을 '없음'으로 읽는 쪽은 있는 걸 없다고 착각한다. 0 은 0 이다.
        """
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = DEFAULT_LIMIT
        return max(0, min(n, MAX_LIMIT))

    def max_seq(self) -> int:
        """지금까지 삽입된 가장 큰 순번(= 커서의 끝). 빈 표면 0.

        AUTOINCREMENT 라 정리(_trim)로 행이 사라져도 이 값은 **되돌아가지 않는다** —
        커서가 뒤로 가면 폰이 이미 받은 것을 다시 받거나(중복) 새 것을 건너뛴다.
        """
        row = self._conn().execute("SELECT MAX(seq) FROM mobile_events").fetchone()
        return int(row[0] or 0)

    def page(self, cat: Optional[str] = None, since: Any = None,
             cursor: Any = None, limit: Any = DEFAULT_LIMIT):
        """(레코드들, 다음 커서, 더 남았는지). 모드가 둘이다.

        커서 모드 (`cursor=<n>`) — **삽입 순서(seq)** 오름차순으로 `seq > n` 만.
            빈틈이 없다: 무엇이 발행되든 더 큰 seq 를 받으므로, 과거 시각을 달고
            뒤늦게 들어온 이벤트도 다음 인출에 반드시 걸린다(§7.2 의 일정/Google Tasks,
            한참 뒤에 끝난 작업, NTP 되감김 — 시각 기준 커서는 이걸 **영영** 놓친다).
            돌려주는 커서는 '이번에 받은 마지막 seq' 라 그 이하는 하나도 안 빠졌다.
            폰의 동기화 루프는 이쪽을 쓴다. `more` 가 참이면 곧바로 한 번 더 물어라.
        피드 모드 (기본) — 화면용. 최신 우선(F-4)이고 `since` 는 그 시각 이후만.
            돌려주는 커서는 표의 끝(max_seq)이다: "화면은 방금 채웠으니 증분은
            여기서부터"라는 뜻.

        ⚠ 커서 모드에 `cat` 을 겹치지 않는다. 분류마다 커서가 갈리면 폰이 어느 커서를
        저장했느냐에 따라 이벤트가 새는데, 그 누락은 재현이 거의 불가능하다. 분류는
        화면 필터다 — v9 도 받아 온 목록을 클라이언트에서 거른다(mivis_mobile_v9.html).
        """
        n = self._limit(limit)
        if cat not in (None, ""):
            cat = str(cat).strip()
            if cat not in CATS:
                raise ValueError("모르는 분류: %r" % (cat,))
        else:
            cat = None

        if cursor not in (None, ""):
            if cat:
                raise ValueError("cursor 와 cat 은 함께 못 쓴다 — 증분은 전체로 받고 "
                                 "분류는 화면에서 걸러라")
            try:
                cur = int(str(cursor).strip())
            except (TypeError, ValueError):
                raise ValueError("cursor 는 정수여야 한다: %r" % (cursor,))
            # +1 을 더 떠서 '뒤에 더 있나'를 안다(COUNT 를 한 번 더 치지 않으려고).
            rows = self._conn().execute(
                "SELECT * FROM mobile_events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (cur, n + 1)).fetchall()
            more = len(rows) > n
            rows = rows[:n]
            return ([_record(r) for r in rows],
                    int(rows[-1]["seq"]) if rows else cur, more)

        sql = "SELECT * FROM mobile_events"
        where, params = [], []
        if cat:
            where.append("cat = ?")
            params.append(cat)
        if since not in (None, ""):
            s = str(since).strip()
            if s.isdigit():
                # ⚠ 숫자만 온 since 를 커서로 넘겨짚지 않는다. epoch 초(17억)를 커서로
                # 읽으면 `seq > 17억` 이라 **영원히 빈 목록**을 주게 되고, 폰은 아무
                # 오류도 못 보고 조용히 알림이 끊긴다. 틀렸다고 말해 주는 편이 낫다.
                raise ValueError("since 는 ISO8601 시각이다 — 증분 인출은 "
                                 "?cursor=%s 로 물어라" % s)
            where.append("epoch > ?")
            params.append(_parse_ts(s).timestamp())
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY epoch DESC, seq DESC LIMIT ?"
        params.append(n + 1)
        rows = self._conn().execute(sql, params).fetchall()
        more = len(rows) > n
        return [_record(r) for r in rows[:n]], self.max_seq(), more

    def list(self, cat: Optional[str] = None, since: Any = None,
             limit: int = DEFAULT_LIMIT, cursor: Any = None) -> List[Dict[str, Any]]:
        """`page()` 에서 레코드만. HTTP 를 안 타는 본체 호출부용."""
        return self.page(cat=cat, since=since, cursor=cursor, limit=limit)[0]

    def unread_count(self) -> int:
        return int(self._conn().execute(
            "SELECT COUNT(*) FROM mobile_events WHERE unread = 1").fetchone()[0])

    def count(self) -> int:
        return int(self._conn().execute(
            "SELECT COUNT(*) FROM mobile_events").fetchone()[0])

    def state(self, ids: Iterable[str]) -> Dict[str, List[str]]:
        """폰이 들고 있는 알림 id 들을 서버와 대조한다(설계서 F-6 '동기화').

        gone — 서버에 없다(정리됐다). 폰은 그 알림을 지운다.
        read — 서버에서 이미 읽음. 폰은 뱃지에서 뺀다.
        """
        want: List[str] = []
        for i in ids or []:
            s = str(i or "").strip()
            if s and s not in want:
                want.append(s)           # 입력 순서를 지킨다(폰이 그대로 훑는다)
        if not want:
            return {"gone": [], "read": []}
        if len(want) > MAX_STATE_IDS:
            raise ValueError("한 번에 %d개까지만 대조할 수 있다(요청 %d개)"
                             % (MAX_STATE_IDS, len(want)))
        rows = self._conn().execute(
            "SELECT id, unread FROM mobile_events WHERE id IN (%s)"
            % ",".join("?" * len(want)), want).fetchall()
        here = {r["id"]: bool(r["unread"]) for r in rows}
        return {
            "gone": [i for i in want if i not in here],
            "read": [i for i in want if i in here and not here[i]],
        }

    # ── 상태 변경 ───────────────────────────────────────────────────────────
    def mark_read(self, event_id: str) -> bool:
        """읽음 처리. 그런 이벤트가 없으면 False — 없는 걸 처리했다고 하지 않는다.

        UPDATE 의 rowcount 는 '값이 바뀐 행'이 아니라 '조건에 맞은 행' 수다. 그래서
        이미 읽은 이벤트를 또 읽음 처리해도 True 다(멱등) — 폰이 재시도해도 안전하다.
        """
        conn = self._conn()
        with self._lock:
            return bool(conn.execute("UPDATE mobile_events SET unread = 0 WHERE id = ?",
                                     (str(event_id),)).rowcount)

    def mark_all_read(self) -> int:
        conn = self._conn()
        with self._lock:
            return int(conn.execute(
                "UPDATE mobile_events SET unread = 0 WHERE unread = 1").rowcount or 0)

    def dismiss(self, event_id: str) -> bool:
        """정리 = 목록에서 제거(F-4). 없으면 False."""
        conn = self._conn()
        with self._lock:
            return bool(conn.execute("DELETE FROM mobile_events WHERE id = ?",
                                     (str(event_id),)).rowcount)


# ─── 라우트 ─────────────────────────────────────────────────────────────────
def register(api, deps):
    """FastAPI 앱에 활동 피드 라우트를 붙이고 저장소를 돌려준다.

    ⚠ 이미 registry 에 저장소가 있으면 **그걸 쓴다**. 게이트웨이보다 먼저 본체가
    저장소를 세워 두는 배선(설정이 꺼져 있어도 이벤트는 쌓여야 하니까)에서 여기가
    또 하나를 만들면, 같은 파일을 두 인스턴스가 여는 것까지는 견디지만 **subscribe
    목록이 갈라져** 푸시가 한쪽에서 난 이벤트만 보게 된다 — 절반만 오는 알림이
    안 오는 알림보다 찾기 어렵다.
    """
    store = None
    try:
        store = deps.registry.get("events")
    except Exception:
        pass
    if not isinstance(store, MobileEventStore):
        store = MobileEventStore(Path(deps.state_dir()) / DB_NAME)
    try:
        deps.registry["events"] = store      # 푸시 모듈이 여기서 꺼내 간다
    except Exception as e:
        # ⚠ 조용히 삼키면 안 된다. 푸시 모듈은 저장소를 **여기서만** 찾으므로, 이게
        # 실패하면 이벤트는 쌓이는데 **모든 웨이크가 영영 안 나간다** — 그런데 화면
        # 어디에도 단서가 없어 "알림이 왜 안 오지"로 며칠을 태운다. 기능은 계속
        # 살려 두되(피드는 정상이다) 이유는 반드시 남긴다.
        logger.error("이벤트 저장소를 registry 에 못 올렸다 — FCM 웨이크가 안 나간다"
                     "(피드 조회는 정상): %s", e, exc_info=True)
    logger.info("활동 이벤트 저장소: %s (%d건, 미읽음 %d건)",
                store.db_path, store.count(), store.unread_count())

    def _bad(e: Exception):
        return HTTPException(status_code=400, detail=str(e))

    def _int_arg(name: str, raw: Any, default: int) -> int:
        """정수 쿼리를 **직접** 판다.

        ⚠ `limit: int` 로 선언하면 FastAPI 가 라우트 본문에 들어오기도 전에 422 로
        끊는다 — 즉 인증(`deps.auth`) **앞**이다. 토큰 없이 `?limit=abc` 만 던져도
        파라미터 이름과 기대 타입이 그대로 새어 나오고(입구는 하나뿐인 토큰으로
        지키는 물건이다), 오류 모양도 이 게이트웨이의 `{"ok":false,"error":…}` 가
        아니라 `{"detail":[…]}` 라 폰의 오류 처리에 안 걸린다.
        앱 수준에서 422 핸들러를 다는 길도 있지만 그건 게이트웨이(mobile_gateway)의
        몫이고, 여기서 남의 앱 설정을 건드리면 '이 모듈만 빠져도 나머지는 산다'는
        성질이 깨진다. 그래서 문자열로 받아 **인증 뒤에** 여기서 판다.
        """
        if raw is None or str(raw).strip() == "":
            return default
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            raise HTTPException(status_code=400,
                                detail="%s 는 정수여야 한다: %r" % (name, raw))

    # ── 목록 ────────────────────────────────────────────────────────────────
    # ⚠ 이 아래 라우트는 전부 **동기 `def`** 다. `async def` 로 두면 안 된다:
    #   본문이 전부 동기 SQLite + RLock 이라 이벤트 루프를 통째로 붙잡고, 그동안
    #   같은 앱의 `/v1/health`·`/v1/call/start`·`/v1/call/{id}/say` 까지 함께 선다
    #   (실측: 다른 스레드가 저장소 락을 1초 쥐면 health 응답도 1초로 밀렸다).
    #   FastAPI 는 동기 `def` 엔드포인트를 스레드풀에서 돌려 주므로 그때는 이 모듈만
    #   기다린다. mobile_link 도 같은 이유로 `def` 다.
    @api.get("/v1/events")
    def events_list(request: Request, cat: Optional[str] = None,
                    since: Optional[str] = None, cursor: Optional[str] = None,
                    limit: Optional[str] = None):
        """활동 피드. **증분 인출은 `?cursor=<앞선 응답의 cursor>`** 로 한다.

        응답 봉투에 `cursor`(다음에 물어볼 값)와 `more`(아직 남았다)를 얹는다.
        §7.2 레코드 모양은 그대로다 — 커서는 레코드가 아니라 봉투에 실린다.
        `?since=<시각>` 은 옛 클라이언트용으로 남겼지만 과거 시각을 달고 뒤늦게
        들어온 이벤트를 놓친다(모듈 도크스트링 참고).
        """
        deps.auth(request)
        try:
            events, next_cursor, more = store.page(
                cat=cat, since=since, cursor=cursor,
                limit=_int_arg("limit", limit, DEFAULT_LIMIT))
        except ValueError as e:
            # 모르는 분류로 물으면 빈 목록이 아니라 **틀렸다고** 답한다. 빈 목록은
            # "그 분류에 아무것도 없음"과 구별되지 않는다.
            raise _bad(e)
        except OSError as e:
            # ⚠ 못 읽는 시각(오프셋 없는 1970 이전 등)은 Windows 에서 ValueError 가
            # 아니라 **OSError(EINVAL)** 로 튄다. 저장소에서 이미 막아 두었지만 이
            # 그물이 없으면 잘못된 쿼리 한 줄이 500 이 된다 — 클라이언트 잘못은 400 이다.
            raise _bad(e)
        return {"ok": True, "events": events, "unread": store.unread_count(),
                "cursor": next_cursor, "more": more}

    # ⚠ 이 라우트는 반드시 `/v1/events/{event_id}` **앞**에 등록한다. Starlette 은
    # 등록 순서대로 맞춰 보므로, 뒤에 두면 'state' 가 event_id 로 먹히고 이 경로는
    # 영원히 404 를 돌려준다(그리고 아무도 이유를 모른다).
    @api.get("/v1/events/state")
    def events_state(request: Request, ids: Optional[str] = None):
        """resume 동기화 — 폰이 들고 있는 알림이 아직 유효한지 묻는다(F-6)."""
        deps.auth(request)
        want = [s.strip() for s in (ids or "").split(",") if s.strip()]
        try:
            res = store.state(want)
        except ValueError as e:
            raise _bad(e)
        return {"ok": True, **res}

    @api.get("/v1/events/{event_id}")
    def events_get(event_id: str, request: Request):
        """FCM 으로 깨어난 뒤 본문을 인출하는 경로(§7.3 — 페이로드에는 내용이 없다)."""
        deps.auth(request)
        rec = store.get(event_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such event")
        return {"ok": True, "event": rec}

    # ── 읽음 / 정리 ─────────────────────────────────────────────────────────
    # 없는 id 에 404 를 주는 것은 폰에 쓸모 있는 정보다: "PC 에서 이미 정리됨" 이라는
    # 뜻이고, 폰은 그 알림을 지우면 된다(F-6 동기화와 같은 결론).
    @api.post("/v1/events/read-all")
    def events_read_all(request: Request):
        deps.auth(request)
        store.mark_all_read()
        return {"ok": True, "unread": store.unread_count()}

    @api.post("/v1/events/{event_id}/read")
    def events_read(event_id: str, request: Request):
        deps.auth(request)
        if not store.mark_read(event_id):
            raise HTTPException(status_code=404, detail="no such event")
        return {"ok": True, "unread": store.unread_count()}

    @api.post("/v1/events/{event_id}/dismiss")
    def events_dismiss(event_id: str, request: Request):
        deps.auth(request)
        if not store.dismiss(event_id):
            raise HTTPException(status_code=404, detail="no such event")
        return {"ok": True, "unread": store.unread_count()}

    return store
