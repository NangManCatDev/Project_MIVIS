# -*- coding: utf-8 -*-
"""모바일 세션 — 폰 헤더가 주장하는 숫자와 화면에 실제로 그려지는 것을 일치시킨다.

왜 이 모듈이 있는가
-------------------
프로토타입(v9)은 부팅 직후 헤더에 `24턴` 이라고 써 놓고 대화창은 비어 있었다
(`turnNo=24` 가 그냥 상수였다). 그 모순이 이 모듈의 존재 이유다 — 숫자와 내용은
**같은 곳**에서 나와야 하고, 그 한 곳은 이 레포의 SQLite `conversation_events` 다.
헤더가 24를 말했으면 폰은 그 24개를 거슬러 올라가 받아올 수 있어야 한다.

무엇을 나누고 무엇을 합쳤는가
-----------------------------
    복원(직전 2턴) ↔ 거슬러 올라가기(위로 스크롤)  → **합쳤다.**
        둘 다 "이 대화의 어느 지점부터 N개"라는 같은 질의다. 따로 짜면 한쪽만
        `[emotion:]` 을 지우는 식으로 두 화면이 서로 다른 글을 보여 준다.
    세션 **생성**                                   → **여기서 안 한다.**
        CallSessionManager.start() 에 위임한다(아래 `new` 의 ⚠ 참조).
    세션 **상태 판정**(live/ended)                  → 여기서 한다.
        통화 객체가 살아 있느냐 하나로 갈린다. 폰이 스스로 정하면 PC 와 어긋난다.

길이 상한은 폰의 규칙이다
-------------------------
설계서 §6.5 의 "60개 초과 시 앞 20개 제거"는 **폰 DOM 의 규칙**이지 서버 규칙이 아니다.
원본은 PC 에 있으므로 손실이 아니고, 그래서 서버는 `/history` 로 잘려나간 앞부분을
언제든 다시 줄 수 있어야 한다. 그 반대(서버가 지워 버리는 것)는 되돌릴 수 없다.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ⚠ 모듈 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 푼다. 함수 안에서
# import 하면 `Request` 를 못 찾아 경로 인자를 쿼리 파라미터로 오인하고 모든 엔드포인트가
# 422 로 죽는다(이 레포에서 실제로 겪은 사고다 — mobile_gateway.py 의 같은 주석 참조).
from fastapi import Request, HTTPException

logger = logging.getLogger(__name__)

# 이력의 정본. conversation_events 에서 '대화'로 치는 것은 이 둘뿐이다
# (user_activity 는 cid 가 NULL 인 사람 단위 존재 핑이라 턴이 아니다).
MSG_TYPES = ("user_message", "ai_message")

# 부팅 복원 기본 개수(§6.5 — 직전 턴 2개를 흐리게).
DEFAULT_RESTORE = 2
# 한 번에 돌려줄 수 있는 상한. 폰이 화면에 들고 있는 상한(60)과 같은 수로 맞춘다 —
# 그보다 많이 줘 봐야 폰이 받자마자 앞을 잘라 버린다.
MAX_PAGE = 60
DEFAULT_PAGE = 30

# 종료 시각을 적어 두는 곳. 통화 세션 객체는 프로세스와 함께 사라지므로, 이게 없으면
# 재시작 뒤엔 "끝났다는 건 아는데 언제 끝났는지는 모른다"가 된다.
STORE_FILE = "mobile_sessions.json"
# 무한히 자라지 않게. 오래된 종료 기록은 폰이 다시 물어볼 일이 없다.
MAX_REMEMBERED = 200

# 저장본에 섞여 있는 **화면용이 아닌** 표식들.
_EMOTION_RE = re.compile(r"\[emotion:\s*([a-zA-Z]+)\s*\]")
_ROUTE_KEY_RE = re.compile(r"\[\[ROUTE:[A-Za-z0-9_-]+\]\]")


def speech_jp(metadata: Any) -> Optional[str]:
    """저장본 metadata → **실제로 발화된 일본어 원문**(설계서 F-7 'TTS 원문').

    app.py `_finish_call_answer` 가 음성 에이전트가 말한 문장을 ai_message 행의
    metadata `speech_jp` 로 붙여 둔다(한국어 답변이 저장된 **뒤**에 알게 되는 값이라
    attach_event_metadata 로 나중에 얹는다).

    ⚠ 없으면 **null 이다.** 빈 문자열이나 한국어 본문으로 대신하지 마라 — 폰은 값이
      있으면 "이게 발화된 문장"이라고 믿고 그대로 일본어 폰트로 그린다. 일본어 모드가
      꺼진 턴, 음성 에이전트가 실패한 턴은 애초에 발화가 없었으므로 null 이 정직하다.
    """
    if not metadata:
        return None
    try:
        meta = json.loads(metadata) or {}
    except Exception:
        return None                    # 깨진 메타 = 모른다. 지어내지 않는다.
    jp = meta.get("speech_jp")
    if not isinstance(jp, str):
        return None
    return jp.strip() or None


def clean_text(text: str) -> str:
    """저장본 → 폰 말풍선에 그대로 실을 수 있는 본문.

    ⚠ DB 에 있는 것은 화면용이 아니라 **저장용** 본문이다. `[emotion:happy]` 는 TTS 가
      참조오디오를 고르는 태그고, `[[ROUTE:r3]]` 는 재시작 뒤 지도 좌표를 되찾는 열쇠라
      app.py 가 **저장본에만** 붙인다. 데스크톱은 렌더러(chat.js)가 둘 다 지우지만
      **폰에는 그 렌더러가 없다** — 여기서 안 지우면 폰 말풍선에 `[emotion:happy]` 가
      그대로 뜬다(통화 스트림에서 똑같은 이유로 이미 한 번 샜던 자리다).
    """
    if not text:
        return ""
    out = _EMOTION_RE.sub("", text)
    out = _ROUTE_KEY_RE.sub("", out)
    # 태그를 빼면 그 자리에 공백이 두 겹 남는다. 말풍선은 공백이 보이는 곳이다.
    return re.sub(r"[ \t]{2,}", " ", out).strip()


class MobileSessionStore:
    """세션 상태 + 이력 읽기. 라우트 없이도 그대로 돌아간다(테스트가 이걸 직접 쓴다)."""

    def __init__(self, deps):
        self.deps = deps
        # ⚠ 트래커의 sqlite 연결은 여러 스레드가 나눠 쓴다(check_same_thread=False).
        #   우리는 읽기만 하지만 커서를 만드는 것도 그 연결을 만지는 일이라 우리 쪽
        #   동시 요청끼리는 줄을 세운다. 앱 스레드의 쓰기와는 sqlite 가 알아서 직렬화한다.
        self._db_lock = threading.Lock()
        self._lock = threading.Lock()
        self._ended: Dict[str, str] = {}
        self._path = Path(deps.state_dir()) / STORE_FILE
        self._load()

    # ─── 종료 기록(파일) ─────────────────────────────────────────────────────
    def _load(self):
        try:
            if self._path.exists():
                data = json.loads(self._path.read_text(encoding="utf-8"))
                self._ended = {str(k): str(v) for k, v in
                               (data.get("ended") or {}).items() if v}
        except Exception as e:
            # 못 읽어도 앱은 돈다 — 종료 시각을 잃을 뿐이고, 그건 null 로 정직하게 말한다.
            logger.warning("세션 종료 기록을 읽지 못했다(%s): %s", self._path, e)
            self._ended = {}

    def _save(self):
        try:
            items = sorted(self._ended.items(), key=lambda kv: kv[1], reverse=True)
            self._ended = dict(items[:MAX_REMEMBERED])
            tmp = self._path.with_name(self._path.name + ".tmp")
            tmp.write_text(json.dumps({"version": 1, "ended": self._ended},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._path)          # 중간에 죽어도 반쪽 파일이 남지 않게
        except Exception as e:
            logger.warning("세션 종료 기록을 쓰지 못했다(%s): %s", self._path, e)

    # ─── DB ──────────────────────────────────────────────────────────────────
    def _conn(self):
        tracker = getattr(self.deps.app, "state_tracker", None)
        conn = getattr(tracker, "conn", None) if tracker is not None else None
        if conn is None:
            # 상태 정직성(§1.2): 못 읽는 것과 없는 것은 다르다. 빈 배열로 답하면 폰은
            # 대화가 지워진 줄 알고 `여기부터 이어서` 선만 그린다.
            raise HTTPException(status_code=503, detail="대화 기록 저장소가 없습니다")
        return conn

    def _query(self, sql: str, args: Tuple) -> List[Any]:
        """읽기 전용 질의.

        ⚠ 트래커에는 `before/limit` 로 거슬러 올라가는 조회가 없어서(get_recent_messages
          는 끝에서 N개뿐) 여기서 직접 읽는다. 즉 이 모듈은
          `conversation_events` 스키마에 묶여 있다 — 그 표가 바뀌면 여기도 같이 바꿔야 한다.
        """
        with self._db_lock:
            cur = self._conn().cursor()
            cur.execute(sql, args)
            return cur.fetchall()

    def _conversation(self, cid: str) -> Dict[str, Any]:
        """대화 메타(없으면 404). 없는 세션을 조용히 빈 세션처럼 다루지 않는다."""
        tracker = getattr(self.deps.app, "state_tracker", None)
        if tracker is None:
            raise HTTPException(status_code=503, detail="대화 기록 저장소가 없습니다")
        meta = tracker.get_conversation(cid) if cid else None
        if not meta:
            raise HTTPException(status_code=404, detail="no such session")
        return meta

    # ─── 통화 세션 ───────────────────────────────────────────────────────────
    def _live_call(self, cid: str):
        """이 cid 로 살아 있는 통화. 없으면 None.

        CallSessionManager 는 통화가 끝나면 `_by_cid` 에서 빼므로 이 조회가 곧
        '살아 있는가'다. 그래도 `alive` 를 한 번 더 본다 — 종료 처리 중간에 걸리면
        아직 남아 있을 수 있다.
        """
        calls = getattr(self.deps, "calls", None)
        if calls is None or not cid:
            return None
        try:
            s = calls.get_by_cid(cid)
        except Exception:
            return None
        return s if (s is not None and getattr(s, "alive", False)) else None

    def _newest_live(self) -> Optional[Dict[str, Any]]:
        """지금 살아 있는 통화 중 가장 최근 것(info dict). 없으면 None."""
        calls = getattr(self.deps, "calls", None)
        if calls is None:
            return None
        try:
            infos = [i for i in (calls.active() or []) if i.get("alive")]
        except Exception as e:
            logger.debug("진행 중 통화 조회 실패(무시): %s", e)
            return None
        if not infos:
            return None
        # 여러 개면 가장 최근 것. 폰은 하나뿐이고 '지금 말하고 있는 통화'가 그 하나다.
        infos.sort(key=lambda i: str(i.get("started_at") or ""), reverse=True)
        return infos[0]

    def live_cid(self) -> Optional[str]:
        """폰이 지금 말하고 있는 대화 id. 다른 모듈이 registry 로 물어본다."""
        info = self._newest_live()
        return info.get("cid") if info else None

    # ─── 턴 수 ───────────────────────────────────────────────────────────────
    def turns(self, cid: str) -> int:
        """이 대화의 **총** 턴 수.

        ⚠ tracker.get_conversation_turn_count() 를 쓰지 않는다 — 그건 `minutes` 창
          안의 개수라 헤더가 말하는 '24턴'과 뜻이 다르다. 헤더는 이 대화 전체를 센다.
        말풍선 하나가 1턴이다(프로토타입 addTurn 이 세는 단위와 같다) — 사용자 말과
        답변을 한 턴으로 묶으면 `restore?turns=2` 가 4개를 돌려주게 된다.
        """
        rows = self._query(
            "SELECT COUNT(*) FROM conversation_events "
            "WHERE conversation_id = ? AND event_type IN (?, ?)",
            (cid, MSG_TYPES[0], MSG_TYPES[1]))
        return int(rows[0][0]) if rows else 0

    # ─── 상태 ────────────────────────────────────────────────────────────────
    def state(self, cid: str) -> Dict[str, Any]:
        """§6.2 — live 면 말할 수 있고, ended 면 컴포저가 잠긴다.

        ⚠ '모르겠다'는 상태를 두지 않는다. 폰이 붙어 있는 채널은 통화 세션 하나뿐이고
          그 객체는 프로세스와 함께 사라진다. 애매하면 **ended** 다 — ended 라고 했는데
          실은 살아 있으면 폰이 `새 세션 시작`을 한 번 더 누를 뿐이지만, live 라고 우기면
          폰은 말을 걸어 놓고 영영 답을 못 받는다.
        """
        meta = self._conversation(cid)
        live = self._live_call(cid)
        turns = self.turns(cid)
        if live is not None:
            return {"ok": True, "cid": cid, "state": "live", "turns": turns,
                    "started_at": live.started_at.isoformat(), "ended_at": None,
                    "title": meta.get("title") or ""}
        with self._lock:
            ended_at = self._ended.get(cid)
        return {"ok": True, "cid": cid, "state": "ended", "turns": turns,
                # 통화 객체가 없으면 시작 시각도 없다. 대화가 만들어진 때가 곧 그 통화가
                # 시작된 때다(CallSessionManager.start 가 둘을 같은 순간에 만든다).
                "started_at": meta.get("created_at") or "",
                "ended_at": ended_at, "title": meta.get("title") or ""}

    def end(self, cid: str) -> Dict[str, Any]:
        """세션 종료. 폰은 `N턴 저장됨 · PC에 남아 있음` 을 띄운다(폰은 저장 주체가 아니다).

        ⚠ 살아 있는 통화가 있으면 **그것도 함께 끊는다.** 세션만 ended 로 칠하고 통화를
          두면 소리 출구(CallSink)가 남아 폰이 끊은 뒤에도 TTS 조각이 계속 쌓인다.
        폰이 재시도해도 안전하게, 이미 끝난 세션의 종료 시각은 덮어쓰지 않는다
        (누를 때마다 시각이 앞으로 밀리면 '언제 끝났나'가 거짓말이 된다).
        """
        self._conversation(cid)
        live = self._live_call(cid)
        calls = getattr(self.deps, "calls", None)
        if live is not None and calls is not None:
            try:
                calls.end(live.call_id)
            except Exception as e:
                logger.error("세션 종료 중 통화를 끊지 못했다(cid=%s): %s", cid, e)
        turns = self.turns(cid)
        with self._lock:
            ended_at = self._ended.get(cid)
            if not ended_at:
                ended_at = datetime.now().isoformat()
                self._ended[cid] = ended_at
                self._save()
        logger.info("모바일 세션 종료: cid=%s (%d턴)", cid, turns)
        return {"ok": True, "cid": cid, "turns": turns, "ended_at": ended_at}

    def new(self, title: Optional[str] = None) -> Dict[str, Any]:
        """새 세션. 살아 있는 통화가 있으면 **그 cid 를 쓴다.**

        ⚠ 여기서 app._create_conversation 을 직접 부르면 안 된다. 그러면 대화 행은
          생기지만 화면 탭·소리 출구(CallSink)·기억 별칭이 없는 반쪽 대화가 된다.
          CallSessionManager.start() 가 그 넷을 한 번에 세운다 — 경로가 둘이 되는 순간
          폰이 `새 세션`을 누를 때마다 PC 화면에 유령 탭이 하나씩 쌓인다.
        """
        calls = getattr(self.deps, "calls", None)
        if calls is None:
            raise HTTPException(status_code=503, detail="통화 채널이 없습니다")
        live = self._newest_live()
        if live is not None:
            # 이미 열려 있는 것을 돌려준다. 폰이 부팅 중 두 번 눌러도 세션이 갈라지지 않는다.
            return {"ok": True, "cid": live["cid"], "title": live.get("title") or "",
                    "call_id": live.get("call_id"), "reused": True}
        res = calls.start(title)
        if not res.get("ok"):
            raise HTTPException(status_code=503,
                                detail=res.get("error") or "세션을 열 수 없습니다")
        return {"ok": True, "cid": res["cid"], "title": res.get("title") or "",
                "call_id": res.get("call_id"), "reused": False}

    # ─── 이력 ────────────────────────────────────────────────────────────────
    def _page(self, cid: str, before: str, limit: int) -> Tuple[List[Dict[str, Any]], bool]:
        """(오래된→최신 순 항목, 더 위에 있는가).

        ⚠ 정렬은 `id` 로 한다. `timestamp` 로 정렬하면 같은 순간에 들어온 두 줄의 앞뒤가
          뒤집혀 답이 질문보다 위에 놓인다. id 는 삽입 순서라 대화 순서와 항상 같다
          (트래커의 get_recent_messages 도 같은 이유로 id 를 쓴다).
        ⚠ 자르는 축은 `timestamp` 다 — 폰이 들고 있는 값이 ts 뿐이기 때문이다. 두 축이
          어긋나도(시계가 뒤로 감기는 경우) 순서는 id 가 지켜 준다.
        """
        if limit <= 0:
            return [], self.turns(cid) > 0
        sql = ("SELECT id, event_type, content, timestamp, metadata FROM conversation_events "
               "WHERE conversation_id = ? AND event_type IN (?, ?) ")
        args: List[Any] = [cid, MSG_TYPES[0], MSG_TYPES[1]]
        before = (before or "").strip()
        if before:
            sql += "AND timestamp < ? "
            args.append(before)
        sql += "ORDER BY id DESC LIMIT ?"
        args.append(limit + 1)          # 한 줄 더 받아 '위에 더 있나'를 세지 않고 안다
        rows = self._query(sql, tuple(args))
        more = len(rows) > limit
        rows = list(reversed(rows[:limit]))

        items = []
        for r in rows:
            is_ai = r["event_type"] != MSG_TYPES[0]
            items.append({
                "who": "assistant" if is_ai else "me",
                "text": clean_text(r["content"] or ""),
                # 실제로 발화된 일본어 원문(설계서 F-7 'TTS 원문').
                # ⚠ 사용자 말풍선에는 발화 원문이 없다 — 폰이 말한 것을 PC 가 일본어로
                #   옮긴 적이 없기 때문이다. 그래서 me 는 항상 null 이다.
                # (예전엔 이 값이 무조건 None 이었다: app.py 가 음성 에이전트의 일본어
                #  전문을 받지 않고 버려서 애초에 저장된 적이 없었다.)
                "jp": speech_jp(r["metadata"]) if is_ai else None,
                # ⚠ 저장된 그대로의 **로컬 나이브 ISO** 다. 오프셋을 지어 붙이지 않는다 —
                #   없는 정보를 만들어 주면 폰이 UTC 로 환산하면서 시각이 통째로 밀린다.
                #   폰은 여기서 HH:MM 만 떼어 쓰고, 이 문자열을 그대로 `before` 로 돌려준다.
                "ts": r["timestamp"] or "",
            })
        return items, more

    def restore(self, cid: str, turns: int = DEFAULT_RESTORE) -> Dict[str, Any]:
        """§6.5 — 직전 턴 몇 개. 폰은 이걸 흐리게 그리고 `여기부터 이어서` 선을 놓는다."""
        st = self.state(cid)
        try:
            n = int(turns)
        except Exception:
            n = DEFAULT_RESTORE
        n = max(0, min(n, MAX_PAGE))
        items, _ = self._page(cid, "", n)
        return {"ok": True, "cid": cid, "turns": st["turns"], "state": st["state"],
                "restored": items}

    def history(self, cid: str, before: str = "",
                limit: int = DEFAULT_PAGE) -> Dict[str, Any]:
        """거슬러 올라가기 — 폰이 앞을 잘라 버린 뒤에도 다시 받아올 수 있게(§6.5).

        `before` 는 폰이 들고 있는 가장 위 항목의 `ts` 를 그대로 되돌려주면 된다.
        """
        self._conversation(cid)
        try:
            n = int(limit)
        except Exception:
            n = DEFAULT_PAGE
        n = max(1, min(n, MAX_PAGE))
        items, more = self._page(cid, before, n)
        return {"ok": True, "cid": cid, "turns": self.turns(cid),
                "items": items, "more": more}


# ─── 라우트 ─────────────────────────────────────────────────────────────────
def register(api, deps):
    """FastAPI 앱에 세션 라우트를 붙이고 store 를 돌려준다."""
    store = MobileSessionStore(deps)
    try:
        deps.registry["session"] = store     # 다른 모듈이 '지금 cid'를 물어볼 수 있게
    except Exception:
        pass

    # ⚠ `/v1/session/new` 를 `/v1/session/{cid}` 보다 **먼저** 등록한다. Starlette 은
    #   등록 순서대로 맞춰 보므로, 뒤에 두면 언젠가 GET 이 붙는 순간 'new' 가 cid 로
    #   먹혀 이 경로가 조용히 404 를 돌려준다(형제 모듈 events 에서 같은 함정을 봤다).
    @api.post("/v1/session/new")
    async def session_new(request: Request):
        deps.auth(request)
        try:
            body = await request.json()
        except Exception:
            body = {}                       # 본문 없이 눌러도 되는 버튼이다
        return store.new((body or {}).get("title") or None)

    @api.get("/v1/session/{cid}")
    async def session_state(cid: str, request: Request):
        deps.auth(request)
        return store.state(cid)

    @api.get("/v1/session/{cid}/restore")
    async def session_restore(cid: str, request: Request, turns: int = DEFAULT_RESTORE):
        deps.auth(request)
        return store.restore(cid, turns)

    @api.get("/v1/session/{cid}/history")
    async def session_history(cid: str, request: Request,
                              before: str = "", limit: int = DEFAULT_PAGE):
        deps.auth(request)
        return store.history(cid, before, limit)

    @api.post("/v1/session/{cid}/end")
    async def session_end(cid: str, request: Request):
        deps.auth(request)
        return store.end(cid)

    return store
