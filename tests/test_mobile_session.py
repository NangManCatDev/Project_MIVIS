# -*- coding: utf-8 -*-
"""모바일 세션 — 상태·복원·거슬러 올라가기.

이 층에서 조용히 잘못될 수 있는 것들:
  ① 헤더는 `24턴`이라 하고 화면은 비어 있는 모순. 숫자와 내용이 다른 곳에서 나오면 생긴다.
  ② 저장본을 그대로 폰에 실어 말풍선에 `[emotion:happy]` / `[[ROUTE:r3]]` 가 뜨는 것.
     데스크톱은 렌더러가 지우지만 **폰에는 그 렌더러가 없다**.
  ③ `새 세션`이 통화와 별개로 대화를 또 만들어 PC 화면에 유령 탭이 쌓이는 것.
  ④ 세션만 끝내고 통화는 살려 둬서, 폰이 끊은 뒤에도 TTS 조각이 계속 쌓이는 것.
  ⑤ 폰이 앞을 잘라 버린 뒤 그 앞부분을 영영 못 받는 것(원본은 PC 에 있는데도).
"""
import io
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py

_STATE = tempfile.mkdtemp(prefix="mivis-sesstest-")
import os
os.environ["MIVIS_STATE_DIR"] = _STATE     # state_paths 가 이걸 본다 (실데이터 격리)

import logging

from fastapi import HTTPException

from main.mobile.call_session import CallSessionManager
from main.conversation.conversation_state_tracker import ConversationStateTracker
from main.mobile.mobile_session import (MobileSessionStore, register, clean_text,
                                 DEFAULT_RESTORE, MAX_PAGE)
from main.speech.voice import VoiceSynthesis

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "s" * 40


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def raises(fn, status):
    """HTTPException 이 그 상태코드로 나는가."""
    try:
        fn()
    except HTTPException as e:
        return e.status_code == status
    except Exception:
        return False
    return False


class FakeGui:
    def __init__(self):
        self.pushes = []

    def push_js(self, fn, *args):
        self.pushes.append((fn, args))

    def add_user_message(self, message, conversation_id=None):
        pass


class FakeApp:
    """CallSessionManager 와 세션 저장소가 실제로 만지는 표면만 세운 대역."""

    def __init__(self, tracker):
        self.state_tracker = tracker
        self.gui = FakeGui()
        self.llm_client = object()
        self.voice_synthesis = VoiceSynthesis(api_url="http://127.0.0.1:9/tts")
        self.tts_enabled = True
        self._call_sinks = {}
        self._chat_taps = {}
        self._default_cid = None
        self.config = {}

    def _create_conversation(self, title=None):
        cid = self.state_tracker.create_conversation(title or "새 대화")
        return {"ok": True, "id": cid, "title": title}

    def _process_user_message(self, message, conversation_id=None):
        pass


def harness(sub="a"):
    """게이트웨이 없이 deps 만 세운다 — 배선은 게이트웨이가 하지만 검사는 그것 없이 돈다."""
    d = Path(_STATE) / sub
    d.mkdir(parents=True, exist_ok=True)
    tracker = ConversationStateTracker(db_path=str(d / "t.db"))
    app = FakeApp(tracker)
    app._default_cid = tracker.create_conversation("메인 대화")
    calls = CallSessionManager(app)
    deps = SimpleNamespace(
        auth=lambda request: None,
        app=app,
        calls=calls,
        state_dir=lambda: d,
        character=lambda: "YUUKA",
        registry={},
    )
    return app, calls, tracker, deps


def seed(tracker, cid, pairs, base=None):
    """(사용자말, 답변) 쌍을 시간 순서로 심는다.

    ⚠ 타임스탬프를 명시한다. datetime.now() 로 연달아 넣으면 같은 마이크로초가 나올 수
      있고, 그러면 `before` 페이징 검사가 기계에 따라 흔들린다.
    """
    base = base or datetime(2026, 8, 19, 9, 0, 0)
    n = 0
    for u, a in pairs:
        tracker.track_user_message(cid, u, timestamp=base + timedelta(seconds=n)); n += 1
        tracker.track_ai_message(cid, a, timestamp=base + timedelta(seconds=n)); n += 1


print("\n[1] 복원 — 헤더의 숫자와 화면의 내용이 같은 곳에서 나오는가")

app, calls, tracker, deps = harness("a")
store = MobileSessionStore(deps)

cid = tracker.create_conversation("어제 통화")
seed(tracker, cid, [("오늘 FAT 남은 거 있어?", "냉각 계통 2건이 남아 있습니다."),
                    ("2번 센서 로그도 볼 수 있어?", "원본은 없어 캐시로 대신합니다."),
                    ("그럼 그걸로 해줘", "네, 준비해 두겠습니다.")])

r = store.restore(cid)
check("★ 총 턴 수를 이력에서 센다(헤더가 지어내지 않는다)", r["turns"] == 6, r["turns"])
check("기본은 직전 2턴(§6.5)", len(r["restored"]) == DEFAULT_RESTORE, r["restored"])
check("오래된→최신 순이다(답이 질문 위로 올라가지 않게)",
      [t["who"] for t in r["restored"]] == ["me", "assistant"],
      [t["who"] for t in r["restored"]])
check("직전 턴이다(맨 앞이 아니라)",
      r["restored"][-1]["text"] == "네, 준비해 두겠습니다.", r["restored"][-1])

r4 = store.restore(cid, turns=4)
check("몇 개를 줄지는 폰이 정한다", len(r4["restored"]) == 4, len(r4["restored"]))
r0 = store.restore(cid, turns=0)
check("0개를 달라면 0개를 준다(그래도 총 턴 수는 정직하게)",
      r0["restored"] == [] and r0["turns"] == 6, r0)
check("한 번에 주는 양에는 상한이 있다(폰이 어차피 앞을 자른다)",
      len(store.restore(cid, turns=9999)["restored"]) <= MAX_PAGE)

check("없는 세션은 404 — 빈 대화인 척하지 않는다",
      raises(lambda: store.restore("없는-cid"), 404))
check("빈 대화는 빈 목록 + 0턴(이건 진짜 없는 것이다)",
      store.restore(app._default_cid) == {"ok": True, "cid": app._default_cid,
                                          "turns": 0, "state": "ended", "restored": []},
      store.restore(app._default_cid))


print("\n[2] 폰에는 렌더러가 없다 — 저장용 표식이 말풍선에 새지 않는가")

cid2 = tracker.create_conversation("표식 섞인 대화")
tracker.track_user_message(cid2, "역까지 어떻게 가?")
tracker.track_ai_message(cid2, "지하철 2호선으로 20분입니다.[emotion:happy] [[ROUTE:r3]]")
got = store.restore(cid2, turns=1)["restored"][0]
check("★ [emotion:xxx] 가 폰 말풍선에 새지 않는다", "emotion" not in got["text"], got["text"])
check("★ [[ROUTE:id]] 도 새지 않는다(폰은 지도를 그리지 못한다)",
      "ROUTE" not in got["text"], got["text"])
check("본문은 그대로 남는다", got["text"] == "지하철 2호선으로 20분입니다.", got["text"])
check("태그 자리에 공백 두 겹이 남지 않는다",
      clean_text("가운데[emotion:sad]  뒤") == "가운데 뒤", clean_text("가운데[emotion:sad]  뒤"))


print("\n[3] TTS 원문(jp) — 실제로 발화된 일본어만 싣는가")

# 이 값은 오래 **무조건 null** 이었다: app.py 가 음성 에이전트의 일본어를 받지 않고
# 버려서 애초에 저장된 적이 없었다. 지금은 app.py `_finish_call_answer` 가 ai_message
# 행의 metadata 에 speech_jp 로 얹고, 여기가 그것을 꺼낸다. 무너지는 방향은 둘:
#   ① 안 꺼낸다            → 폰의 원문 칸이 도로 빈칸이 된다.
#   ② 없는데 뭔가를 채운다 → 폰은 값이 있으면 '발화된 문장'이라 믿고 그대로 그린다.

check("발화한 적 없는 대화의 jp 는 null 이다(빈 문자열로 채우지 않는다)",
      all(t["jp"] is None for t in store.restore(cid, turns=6)["restored"]))

cid_jp = tracker.create_conversation("일본어를 말한 통화")
tracker.track_user_message(cid_jp, "안녕")
row = tracker.track_ai_message(cid_jp, "안녕하세요")
tracker.attach_event_metadata(row, {"speech_jp": "こんにちは。"})
got = store.restore(cid_jp, turns=2)["restored"]
check("★ 답변 말풍선이 발화된 일본어를 함께 싣는다", got[-1]["jp"] == "こんにちは。", got)
check("사용자 말풍선의 jp 는 null(폰이 한 말을 일본어로 옮긴 적이 없다)",
      got[0]["who"] == "me" and got[0]["jp"] is None, got[0])
check("거슬러 올라가기도 같은 값을 준다(복원과 한 질의라야 두 화면이 안 갈린다)",
      store.history(cid_jp)["items"][-1]["jp"] == "こんにちは。",
      store.history(cid_jp)["items"])

tracker.attach_event_metadata(row, {"speech_jp": "   "})
check("공백뿐인 원문은 null 로 돌린다(폰에 빈 원문 칸만 뜨지 않게)",
      store.restore(cid_jp, turns=1)["restored"][0]["jp"] is None)
tracker.conn.execute("UPDATE conversation_events SET metadata='{깨진' WHERE id=?", (row,))
tracker.conn.commit()
check("메타가 깨져 있으면 null(추측해서 채우지 않는다)",
      store.restore(cid_jp, turns=1)["restored"][0]["jp"] is None)

appsrc = app_source()
check("본체가 그 값을 실제로 남긴다(여기만 고치면 영원히 빈칸이다)",
      'attach_event_metadata(ai_row_id, {"speech_jp": jp})' in appsrc)


print("\n[4] 세션 상태 — live 와 ended 를 폰이 아니라 PC 가 정한다")

s = calls.start()
lcid = s["cid"]
st = store.state(lcid)
check("통화가 살아 있으면 live", st["state"] == "live", st)
check("시작 시각을 통화에서 가져온다", st["started_at"] and not st["ended_at"], st)
check("ended 세션은 시작 시각을 대화 생성 시각으로 답한다",
      store.state(cid)["state"] == "ended" and store.state(cid)["started_at"], store.state(cid))
check("모르면 ended 다(live 라고 우기면 폰이 말을 걸고 답을 못 받는다)",
      store.state(app._default_cid)["state"] == "ended")
check("없는 세션은 404", raises(lambda: store.state("없는-cid"), 404))
check("live 인 동안 ended_at 은 null(끝나지 않았으니까)", st["ended_at"] is None)
check("registry 로 '지금 말하는 cid'를 물어볼 수 있다", store.live_cid() == lcid, store.live_cid())


print("\n[5] 종료 — 폰은 저장 주체가 아니다")

calls.say(s["call_id"], "우유 사두라고 적어줘")
e = store.end(lcid)
check("종료가 턴 수를 알려준다(폰의 `N턴 저장됨` 문구)", e["ok"] and e["turns"] >= 1, e)
check("★ 살아 있던 통화도 함께 끊긴다(소리 출구가 남으면 조각이 계속 쌓인다)",
      lcid not in app._call_sinks, list(app._call_sinks))
check("관찰자도 떨어진다", lcid not in app._chat_taps)
after = store.state(lcid)
check("세션이 ended 로 바뀐다", after["state"] == "ended", after)
check("종료 시각이 남는다", after["ended_at"] == e["ended_at"], after)

again = store.end(lcid)
check("★ 두 번 눌러도 종료 시각이 앞으로 밀리지 않는다(폰은 재시도한다)",
      again["ended_at"] == e["ended_at"], (e["ended_at"], again["ended_at"]))
check("없는 세션은 끝냈다고 말하지 않는다", raises(lambda: store.end("없는-cid"), 404))

store2 = MobileSessionStore(deps)
check("종료 기록은 프로세스를 넘어 남는다(재시작 뒤 '언제 끝났나'를 답할 수 있게)",
      store2.state(lcid)["ended_at"] == e["ended_at"], store2.state(lcid))
check("기록 파일은 상태 폴더 안이다",
      (Path(_STATE) / "a" / "mobile_sessions.json").exists())


print("\n[6] 새 세션 — 같은 것을 두 번 만들지 않는가")

before_n = len(tracker.list_conversations())
live = calls.start()
n_after_call = len(tracker.list_conversations())
res = store.new()
check("★ 통화가 살아 있으면 그 cid 를 쓴다", res["cid"] == live["cid"], res)
check("★ 대화를 또 만들지 않는다(PC 화면에 유령 탭이 쌓인다)",
      len(tracker.list_conversations()) == n_after_call, tracker.list_conversations())
check("재사용이라고 말해 준다", res.get("reused") is True, res)

store.end(live["cid"])
tabs_before = len([p for p in app.gui.pushes if p[0] == "openChatTab"])
fresh = store.new()
check("통화가 없으면 새로 연다", fresh["ok"] and fresh["cid"] != live["cid"], fresh)
check("새로 만든 것이라고 말해 준다", fresh.get("reused") is False, fresh)
check("★ 대화 생성 경로는 하나다 — 탭·소리 출구가 함께 선다(CallSessionManager)",
      len([p for p in app.gui.pushes if p[0] == "openChatTab"]) == tabs_before + 1
      and fresh["cid"] in app._call_sinks, app.gui.pushes[-2:])
check("새 세션도 처음엔 live", store.state(fresh["cid"])["state"] == "live")
store.end(fresh["cid"])

deps_nocall = SimpleNamespace(auth=deps.auth, app=app, calls=None,
                              state_dir=deps.state_dir, character=deps.character,
                              registry={})
check("통화 채널이 없으면 못 연다고 말한다(빈 cid 를 지어내지 않는다)",
      raises(lambda: MobileSessionStore(deps_nocall).new(), 503))


print("\n[7] 거슬러 올라가기 — 폰이 잘라낸 앞부분을 다시 줄 수 있는가")

app2, calls2, tracker2, deps2 = harness("b")
st2 = MobileSessionStore(deps2)
long_cid = tracker2.create_conversation("긴 대화")
seed(tracker2, long_cid, [("q%d" % i, "a%d" % i) for i in range(10)])   # 20턴

p1 = st2.history(long_cid, limit=4)
check("가장 최근부터 준다", [t["text"] for t in p1["items"]] == ["q8", "a8", "q9", "a9"],
      [t["text"] for t in p1["items"]])
check("★ 위에 더 있다고 알려 준다(폰이 '더 불러오기'를 내밀 수 있게)", p1["more"] is True)
check("총 턴 수도 함께 준다", p1["turns"] == 20, p1["turns"])

p2 = st2.history(long_cid, before=p1["items"][0]["ts"], limit=4)
check("★ 받은 ts 를 그대로 돌려주면 그 앞을 준다",
      [t["text"] for t in p2["items"]] == ["q6", "a6", "q7", "a7"],
      [t["text"] for t in p2["items"]])
check("겹치지 않는다(같은 말풍선이 두 번 그려지지 않게)",
      p2["items"][-1]["ts"] < p1["items"][0]["ts"])

cursor, seen, guard = p2["items"][0]["ts"], 8, 0
while guard < 20:
    guard += 1
    page = st2.history(long_cid, before=cursor, limit=4)
    seen += len(page["items"])
    if not page["more"] or not page["items"]:
        break
    cursor = page["items"][0]["ts"]
check("★ 맨 앞까지 거슬러 올라가면 전부 받는다(원본은 PC 에 있으니 손실이 아니다)",
      seen == 20, seen)
check("맨 앞에서는 더 없다고 말한다", not st2.history(long_cid, before="2026-08-19T09:00:00",
                                                     limit=4)["more"])
check("limit 에 상한이 있다", len(st2.history(long_cid, limit=9999)["items"]) <= MAX_PAGE)
check("limit 0 은 1로 올린다(빈 페이지를 무한히 받는 함정 방지)",
      len(st2.history(long_cid, limit=0)["items"]) == 1)
check("없는 세션은 404", raises(lambda: st2.history("없는-cid"), 404))


print("\n[8] 기록 저장소가 없을 때 — 못 하면 못 한다고 말하는가")

blind = SimpleNamespace(auth=deps2.auth, app=SimpleNamespace(state_tracker=None),
                        calls=None, state_dir=deps2.state_dir,
                        character=lambda: "", registry={})
bs = MobileSessionStore(blind)
check("★ 빈 목록이 아니라 503 이다(빈 목록은 '대화가 지워졌다'로 읽힌다)",
      raises(lambda: bs.restore("아무거나"), 503))
check("상태 조회도 마찬가지", raises(lambda: bs.state("아무거나"), 503))


print("\n[9] 라우트 — 경로와 자물쇠")

from fastapi import FastAPI
from fastapi.testclient import TestClient


def authed(request):
    got = request.headers.get("authorization") or ""
    if got != "Bearer " + TOKEN:
        raise HTTPException(status_code=401, detail="unauthorized")


app3, calls3, tracker3, deps3 = harness("c")
deps3.auth = authed
api = FastAPI()
rstore = register(api, deps3)
check("register 가 store 를 돌려준다", isinstance(rstore, MobileSessionStore))
check("registry 에도 넣는다(다른 모듈이 꺼내 쓰게)", deps3.registry.get("session") is rstore)

client = TestClient(api)
H = {"Authorization": "Bearer " + TOKEN}

rcid = tracker3.create_conversation("라우트용")
seed(tracker3, rcid, [("안녕", "안녕하세요."), ("잘 지내?", "네, 잘 지냅니다.")])

paths = [("get", "/v1/session/%s" % rcid), ("get", "/v1/session/%s/restore" % rcid),
         ("get", "/v1/session/%s/history" % rcid), ("post", "/v1/session/%s/end" % rcid),
         ("post", "/v1/session/new")]
locked = [p for m, p in paths if getattr(client, m)(p).status_code != 401]
check("★ 모든 경로가 토큰을 요구한다", not locked, "안 잠긴 곳: " + str(locked))

r = client.get("/v1/session/%s/restore?turns=3" % rcid, headers=H)
check("복원 경로가 설계서대로다", r.status_code == 200, r.text)
body = r.json()
check("계약대로 답한다(ok/cid/turns/state/restored)",
      set(["ok", "cid", "turns", "state", "restored"]) == set(body.keys()), body.keys())
check("항목 계약대로다(who/text/jp/ts)",
      set(body["restored"][0].keys()) == set(["who", "text", "jp", "ts"]),
      body["restored"][0])
check("who 는 me/assistant 다",
      set(t["who"] for t in body["restored"]) <= set(["me", "assistant"]), body["restored"])

r = client.get("/v1/session/%s" % rcid, headers=H).json()
check("상태 경로가 답한다(ok/state/turns/started_at/ended_at)",
      set(["ok", "state", "turns", "started_at", "ended_at"]) <= set(r.keys()), r)

r = client.post("/v1/session/new", headers=H)
check("새 세션은 본문 없이도 열린다", r.status_code == 200 and r.json().get("cid"), r.text)
newcid = r.json()["cid"]
check("★ /new 가 cid 로 먹히지 않는다(경로 등록 순서)", newcid != "new", newcid)

r = client.post("/v1/session/%s/end" % newcid, headers=H)
check("종료 경로가 턴 수를 준다", r.status_code == 200 and "turns" in r.json(), r.text)
check("없는 세션은 404", client.get("/v1/session/nope", headers=H).status_code == 404)

r = client.get("/v1/session/%s/history?limit=2" % rcid, headers=H).json()
check("거슬러 올라가기 경로가 답한다(items/more)",
      set(["ok", "cid", "turns", "items", "more"]) == set(r.keys()), r.keys())
check("before 를 쿼리로 받는다",
      client.get("/v1/session/%s/history?limit=2&before=%s"
                 % (rcid, r["items"][0]["ts"]), headers=H).status_code == 200)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
