# -*- coding: utf-8 -*-
"""전화 채널 Phase B·C — 통화 세션과 모바일 게이트웨이.

이 층에서 조용히 잘못될 수 있는 것들:
  ① 인증이 느슨하면 같은 tailnet 의 아무 기기가 집 MIVIS 에 말을 건다.
  ② 통화 말풍선에 cid 를 안 실으면 **활성 탭**에 붙는다 — 통화는 포그라운드가 아니라서
     엉뚱한 대화에 남고, 정작 통화 탭은 비어 있다.
  ③ 기억을 통째로 나누면 폰의 MIVIS 가 나를 모르고, 통째로 합치면 통화 잡담이
     데스크톱 맥락을 오염시킨다. 이력만 나뉘고 belief 는 합쳐져야 한다.
  ④ 통화 소리가 PC 스피커로 새면 집에 아무도 없을 때 거실에서 통화가 울린다.
"""
import io
import json
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py

_STATE = tempfile.mkdtemp(prefix="mivis-calltest-")
import os
os.environ["MIVIS_STATE_DIR"] = _STATE     # state_paths 가 이걸 본다 (실데이터 격리)

from main.mobile.call_session import CallSessionManager
from main.mobile.mobile_gateway import build_app, MobileGateway, MIN_TOKEN_LEN
from main.conversation.conversation_state_tracker import ConversationStateTracker
from main.speech.voice import VoiceSynthesis

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "t" * 40


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


class FakeGui:
    def __init__(self):
        self.pushes = []          # (fn, args)
        self.bubbles = []         # (text, cid)

    def push_js(self, fn, *args):
        self.pushes.append((fn, args))

    def add_user_message(self, message, conversation_id=None):
        self.bubbles.append((message, conversation_id))


class FakeApp:
    """CallSessionManager 가 실제로 만지는 표면만 세운 대역."""

    def __init__(self, tracker):
        self.state_tracker = tracker
        self.gui = FakeGui()
        self.llm_client = object()
        self.voice_synthesis = VoiceSynthesis(api_url="http://127.0.0.1:9/tts")
        self.tts_enabled = True
        self._call_sinks = {}
        self._chat_taps = {}
        self._default_cid = None
        self.processed = []       # (text, cid)
        self.config = {}

    def _create_conversation(self, title=None):
        cid = self.state_tracker.create_conversation(title or "새 대화")
        return {"ok": True, "id": cid, "title": title}

    def _process_user_message(self, message, conversation_id=None):
        self.processed.append((message, conversation_id))


def harness():
    tracker = ConversationStateTracker(db_path=str(Path(_STATE) / "t.db"))
    app = FakeApp(tracker)
    app._default_cid = tracker.create_conversation("메인 대화")
    calls = CallSessionManager(app)
    return app, calls, tracker


print("\n[1] 통화 시작 — 대화·출구·탭이 함께 생기는가")

app, calls, tracker = harness()
res = calls.start()
check("통화가 시작된다", res.get("ok"), res)
cid, call_id = res["cid"], res["call_id"]
check("데스크톱 대화와 다른 cid 를 받는다(이력 분리)", cid != app._default_cid)
check("제목에 이모지가 없다(NFR-VIS-03 — 뜻은 아이콘이 나른다)",
      "📞" not in res["title"], res["title"])

tab = [p for p in app.gui.pushes if p[0] == "openChatTab"]
check("화면에 탭을 띄운다", len(tab) == 1, app.gui.pushes)
check("탭이 통화 종류로 뜬다(kind='call' → 전용 스타일·포커스 안 뺏음)",
      tab and tab[0][1][2] == "call", tab)

check("소리 출구가 통화용으로 걸린다", cid in app._call_sinks)
check("★ 통화 소리는 PC 스피커로 가지 않는다",
      app._call_sinks[cid] is not app.voice_synthesis.local_sink)
check("대화 관찰자가 붙는다(게이트웨이가 답을 받아 가게)", cid in app._chat_taps)


print("\n[2] 기억 — 이력은 나누고 belief 는 합치는가")

tracker.set_beliefs(app._default_cid, {"facts": [{"text": "커피를 좋아한다"}]})
shared = tracker.get_beliefs(cid).get("facts") or []
check("★ 통화 세션이 본체의 belief 를 본다(폰의 MIVIS 가 나를 안다)",
      [f["text"] for f in shared] == ["커피를 좋아한다"], shared)

tracker.set_beliefs(cid, {"facts": [{"text": "지금 밖이다"}]})
back = tracker.get_beliefs(app._default_cid).get("facts") or []
check("통화 중 배운 사실이 본체에 남는다(통화가 끝나도 안 사라진다)",
      [f["text"] for f in back] == ["지금 밖이다"], back)

tracker.track_user_message(cid, "통화에서 한 말")
tracker.track_user_message(app._default_cid, "PC 에서 한 말")
rows = tracker.conn.execute(
    "SELECT content FROM conversation_events WHERE conversation_id=?", (cid,)).fetchall()
check("★ 대화 이력은 나뉜다(통화 맥락이 데스크톱을 오염시키지 않는다)",
      [r["content"] for r in rows] == ["통화에서 한 말"], [r["content"] for r in rows])


print("\n[3] 발화 — 말이 제 탭으로 가는가")

r = calls.say(call_id, "오늘 일정 알려줘")
check("발화가 받아들여진다", r.get("ok"), r)
check("LLM 에 통화 cid 로 넘어간다", app.processed == [("오늘 일정 알려줘", cid)], app.processed)
check("★ 말풍선에 cid 가 실린다(생략하면 활성 탭에 붙는다)",
      app.gui.bubbles == [("오늘 일정 알려줘", cid)], app.gui.bubbles)
check("빈 발화는 거절한다", not calls.say(call_id, "   ").get("ok"))
check("없는 통화는 거절한다", not calls.say("nope", "안녕").get("ok"))


print("\n[4] 게이트웨이 — 문이 잠겨 있는가")

from fastapi.testclient import TestClient
api = build_app(app, calls, TOKEN)
client = TestClient(api)

check("토큰 없이 들어오면 401", client.get("/v1/health").status_code == 401)
check("틀린 토큰도 401",
      client.get("/v1/health", headers={"Authorization": "Bearer wrong"}).status_code == 401)
check("Bearer 가 아니면 401",
      client.get("/v1/health", headers={"Authorization": TOKEN}).status_code == 401)

H = {"Authorization": "Bearer " + TOKEN}
h = client.get("/v1/health", headers=H)
check("토큰이 맞으면 통과", h.status_code == 200, h.text)
check("준비 상태를 알려준다(폰이 '꺼짐'과 '준비중'을 구분하게)",
      set(["llm", "tts", "active_calls"]) <= set(h.json().keys()), h.json())

body = json.dumps(h.json(), ensure_ascii=False)
check("★ 응답에 설정·API 키가 실리지 않는다",
      "api_key" not in body and "sk-" not in body, body[:200])


print("\n[5] 게이트웨이 — 통화 한 바퀴")

s = client.post("/v1/call/start", headers=H).json()
c2, cid2 = s["call_id"], s["cid"]
check("통화가 열린다", s.get("ok"), s)

r = client.post("/v1/call/%s/say" % c2, headers=H, json={"text": "우유 사두라고 적어줘"})
check("say 가 통한다", r.status_code == 200, r.text)
check("백엔드가 그 말을 받았다", app.processed[-1] == ("우유 사두라고 적어줘", cid2))

r = client.post("/v1/call/%s/audio" % c2, headers=H,
                data={"turn_id": "t1"}, files={"file": ("t1.wav", b"RIFF" + b"\0" * 100)})
check("원본 음성(STT 보험)이 올라간다", r.status_code == 200, r.text)
saved = calls.audio_dir(cid2) / "t1.wav"
check("음성이 상태 폴더에 보관된다", saved.exists() and saved.stat().st_size == 104)
check("응답이 내부 경로를 흘리지 않는다", "path" not in r.json(), r.json())

r = client.post("/v1/call/%s/audio" % c2, headers=H,
                data={"turn_id": "big"}, files={"file": ("b.wav", b"\0" * (9 * 1024 * 1024))})
check("너무 큰 업로드는 413 으로 막는다", r.status_code == 413, r.status_code)

# MIVIS 가 통화로 말한다 → 조각이 파일로 남고 스트림에 url 이 뜬다
sink = app._call_sinks[cid2]
sink.begin()
sink.play(b"RIFF" + b"\0" * 300)


_cursors = {}


def drain_until(session, kind, limit=20):
    """스트림에는 call_started 등 다른 이벤트도 흐른다 — 찾는 것만 집는다(읽은 데까지 기억)."""
    pos = _cursors.get(id(session), 0)
    for seq, e in (session.wait_events(pos, 0) or [])[:limit]:
        _cursors[id(session)] = seq
        if e and e.get("kind") == kind:
            return e
    return None


ev = drain_until(calls.get(c2), "audio")
check("합성 조각이 스트림에 알려진다", ev and ev["seq"] == 1, ev)
check("바이트가 아니라 가져갈 url 로 온다(끊겨도 그 조각만 다시 받게)",
      ev["url"] == "/v1/call/%s/audio/1" % c2, ev)

r = client.get(ev["url"], headers=H)
check("그 url 로 조각을 받아 간다", r.status_code == 200 and len(r.content) == 304, r.status_code)
check("조각도 토큰이 필요하다", client.get(ev["url"]).status_code == 401)
check("없는 조각은 404", client.get("/v1/call/%s/audio/99" % c2, headers=H).status_code == 404)

r = client.post("/v1/call/%s/end" % c2, headers=H).json()
check("통화가 끝난다", r.get("ok") and r.get("ended_at"), r)
check("출구가 떨어진다(끝난 통화로 소리가 새지 않게)", cid2 not in app._call_sinks)
check("관찰자도 떨어진다", cid2 not in app._chat_taps)
check("끝난 통화에는 더 말할 수 없다", not calls.say(c2, "여보세요").get("ok"))
ended = [p for p in app.gui.pushes if p[0] == "setCallTabState"]
check("탭에 종료를 알린다(맥동 멈춤 + 통화 길이)",
      ended and ended[-1][1][1] == "ended", ended)
check("★ 탭을 자동 보관하지 않는다(끊자마자 사라지면 확인할 수 없다)",
      not any(p[0] == "archive_conversation" for p in app.gui.pushes))


print("\n[6] 기동 판단 — 애매하면 열지 않는가")

def reason(cfg):
    app.config = {"mobile": cfg}
    return MobileGateway(app, calls)._reject_reason(cfg)

check("기본값은 꺼짐(설정을 안 건드리면 아무 문이 안 열린다)", reason({}) is not None)
check("토큰이 없으면 안 뜬다", reason({"enabled": True}) is not None)
check("짧은 토큰은 거절한다",
      reason({"enabled": True, "token": "short"}) is not None)
check("켜고 긴 토큰을 주면 뜬다",
      reason({"enabled": True, "token": TOKEN}) is None)
check("최소 토큰 길이가 넉넉하다", MIN_TOKEN_LEN >= 24, MIN_TOKEN_LEN)


print("\n[7] 배선 — 실제 app.py 가 관찰자를 부르는가")

appsrc = app_source()
check("스트리밍 델타에서 관찰자를 부른다", '_tap(cid, "answer_delta"' in appsrc)
check("응답 끝에서도 부른다", '_tap(cid, "answer_end"' in appsrc)
check("게이트웨이는 서비스 초기화 끝에서 뜬다", "_init_mobile_gateway()" in appsrc)
check("전화 채널 실패가 앱을 세우지 않는다",
      "전화 채널 초기화 실패(무시하고 계속)" in appsrc)
check("오류 말풍선도 cid 를 싣는다(엉뚱한 탭에 뜨지 않게)",
      "self.gui.add_mivis_message(_msg, conversation_id=cid)" in appsrc)
check("★ 통화 스트림에 감정 태그가 새지 않는다(렌더러가 지우는 건 폰에 안 통한다)",
      '_strip_emotion(chunk)' in appsrc
      and '_strip_emotion(display_text or response or "")' in appsrc)
check("★ 답을 못 만들면 폰에도 알린다(화면만 알고 전화는 조용하면 끊긴 줄 안다)",
      appsrc.count('_tap(cid, "error"') >= 2)

gwsrc = io.open("main/mobile/mobile_gateway.py", encoding="utf-8").read()
# 모듈 독스트링은 '왜 8137 을 안 쓰는가'를 설명하느라 그 이름들을 언급한다 —
# 설명과 코드를 갈라서 **코드에** 없는지를 본다.
import ast as _ast
_doc = _ast.get_docstring(_ast.parse(gwsrc)) or ""
_code = gwsrc.replace(_doc, "")
check("★ 렌더러 WS 의 반환 목록을 재사용하지 않는다(평문 API 키가 그쪽에 있다)",
      "_WS_RETURN" not in _code and "settings_get_config" not in _code)
check("설명에 그 이유가 남아 있다(다음 사람이 8137 을 다시 열지 않게)",
      "settings_get_config" in _doc)
check("토큰 비교가 상수 시간(compare_digest)", "hmac.compare_digest" in gwsrc)

js = io.open("main/static/js/chat/chat_tab.js", encoding="utf-8").read()
check("통화 탭은 포커스를 뺏지 않는다",
      "if (!isCall && window.activatePane)" in js and "if (isCall) {" in js)
check("setCallTabState 가 렌더러에 있다", "window.setCallTabState" in js)

css = io.open("main/static/css/style.css", encoding="utf-8").read()
check("통화 색을 토큰으로만 쓴다(하드코딩 금지 — 팔레트 정본은 tokens.css)",
      "var(--call)" in css and "var(--call-rgb)" in css)
tok = io.open("main/static/css/tokens.css", encoding="utf-8").read()
check("통화 토큰이 정본에 있다", "--call:" in tok and "--call-rgb:" in tok)

print("\n[8] 통화 탭 손잡이 — 원본 듣기 / PC 에서 끊기")

# 브리지 이름은 **네 곳**을 다 맞춰야 한다. 한 곳만 빠져도 렌더러에서 'not allowed' 가
# 되고 화면은 조용히 아무 일도 안 한다(이 저장소에서 반복된 실패 모드).
places = {
    "app 콜백 등록": app_source(),
    "JsApi 메서드": io.open("main/gui/webview_gui.py", encoding="utf-8").read(),
    "ws_gui _WS_RETURN": io.open("main/gui/ws_gui.py", encoding="utf-8").read(),
    "preload 허용목록": io.open("electron_poc/preload.js", encoding="utf-8").read(),
}
for name in ("call_audio", "call_hangup"):
    missing = [k for k, src in places.items() if name not in src]
    check("%s 가 네 곳에 다 있다" % name, not missing, "빠진 곳: " + str(missing))

# 실제 MivisApp 의 핸들러를 통화 매니저에 물려 동작을 본다
from main.app import MivisApp
from collections import defaultdict
import threading as _th

real = MivisApp.__new__(MivisApp)
real.logger = logging.getLogger("t")
real._tts_gen = defaultdict(int)
real._tts_gen_lock = _th.Lock()
real._call_sinks = {}
real._chat_taps = {}
real.calls = calls

s3 = calls.start()
c3, cid3 = s3["call_id"], s3["cid"]
calls.say(c3, "우유 사와")
calls.save_audio(c3, "t1", b"RIFF" + b"\0" * 128)

r = real._call_audio(cid3, "t1")
check("원본 음성을 화면으로 돌려준다", r.get("ok") and r.get("b64"), {k: v for k, v in r.items() if k != "b64"})
import base64 as _b64
check("돌려준 바이트가 올려 보낸 것과 같다",
      r.get("ok") and _b64.b64decode(r["b64"]) == b"RIFF" + b"\0" * 128)
check("없는 turn 은 조용히 없다고 답한다(예외로 화면을 깨지 않는다)",
      not real._call_audio(cid3, "없음").get("ok"))

check("PC 에서 끊을 수 있다", real._call_hangup(cid3).get("ok"))
check("끊긴 뒤엔 진행 중 통화가 아니라고 답한다", not real._call_hangup(cid3).get("ok"))
real.calls = None
check("통화 기능이 꺼져 있으면 그렇다고 답한다", not real._call_hangup(cid3).get("ok"))

check("say 가 말풍선에 turn 을 달아 준다(원본 되짚기의 근거)",
      any(p[0] == "tagCallTurn" for p in app.gui.pushes), app.gui.pushes[-3:])

check("통화 pane 에 머리(시작·경과·끊기)가 붙는다",
      "buildCallHeader" in js and "call-elapsed" in js and "call_hangup(cid)" in js)
check("원본 재생 버튼이 라인아트다(NFR-VIS-03 — 이모지 금지)",
      "PLAY_SVG" in js and "🔊" not in js)
check("머리·재생 버튼 스타일이 있다",
      ".call-header" in css and ".call-play" in css)
check("원본이 없을 때 색 말고 형태로도 말한다(P-3)",
      "border-style: dashed" in css.split(".call-play.missing")[1][:200])

print("\n[9] 턴 예산의 tx — 폰이 언제 보냈는지 (설계서 §8.1)")

# tx(폰→PC 전송)는 서버 혼자서는 잴 수 없다. `/say` 본문에 발신 시각이 없어서
# mobile_metrics 의 tx 는 **늘 null** 이었다 — 다섯 구간 중 하나가 통째로 빈 채였다.
# 선택 필드 sent_at_ms 가 그 구간을 연다. 이 층의 실패 모드:
#   ① 안 보냈는데도 예산을 연다     → tx 만 null 인 빈 예산이 매 턴 쌓인다(계측이 아니라 잡음).
#   ② 기기 시계 오차를 지연으로 본다 → 음수나 수십 초가 '전송 시간'으로 화면에 뜬다.
#   ③ 계측 실패가 발화를 막는다      → 계측 때문에 사용자의 말이 사라진다(본말전도).
import time as _time

metrics = api.state.mobile.get("metrics")
check("계측 저장소가 게이트웨이에 붙어 있다", metrics is not None)

s4 = client.post("/v1/call/start", headers=H).json()
c4, cid4 = s4["call_id"], s4["cid"]


def say(**body):
    return client.post("/v1/call/%s/say" % c4, headers=H, json={"text": "안녕", **body})


r = say(turn_id="tx1", sent_at_ms=_time.time() * 1000 - 40)
check("발신 시각을 실어도 say 는 그대로 통한다", r.status_code == 200, r.text)
rec = metrics.finish_turn(cid4)
check("★ tx 가 잡힌다(그동안 폰 화면에서 이 구간만 늘 비어 있었다)",
      rec and rec.get("tx") is not None, rec)
check("잰 값이 실제 지연 근처다(40ms 앞선 시각을 보냈다)",
      rec and 30 <= rec["tx"] < 2000, rec)
check("예산이 그 turn 에 붙는다(늦게 온 값이 아무 턴에나 붙지 않게)",
      rec and rec.get("turn_id") == "tx1", rec)

say(turn_id="tx2")
check("★ 발신 시각이 없으면 예산을 아예 열지 않는다(tx 만 null 인 빈 예산은 잡음이다)",
      metrics.finish_turn(cid4) is None)

say(turn_id="tx3", sent_at_ms=_time.time() * 1000 + 5000)      # 폰 시계가 PC 보다 앞선다
rec = metrics.finish_turn(cid4)
check("★ 기기 시계가 앞서면 tx 는 null(음수를 '빨랐다'로 그리지 않는다)",
      rec and rec.get("tx") is None, rec)
check("왜 없는지 이유를 남긴다(화면에서 '안 쟀다'를 설명할 수 있게)",
      rec and "시계" in (rec.get("note") or ""), rec)

say(turn_id="tx4", sent_at_ms=_time.time())                    # 초를 ms 로 착각해 보냄
rec = metrics.finish_turn(cid4)
check("단위를 잘못 보내 거대값이 나와도 null(그건 지연이 아니라 시계 오차다)",
      rec and rec.get("tx") is None, rec)

r = say(turn_id="tx5", sent_at_ms="열두시")
rec = metrics.finish_turn(cid4)
check("숫자가 아니면 null 이고 통화는 그대로 계속된다",
      r.status_code == 200 and rec and rec.get("tx") is None, [r.status_code, rec])

api.state.mobile.pop("metrics")                                # 계측 모듈이 빠진 상태 흉내
r = say(turn_id="tx6", sent_at_ms=_time.time() * 1000 - 10)
check("★ 계측이 없어도 발화는 살아 있다(계측이 통화를 막지 않는다)",
      r.status_code == 200 and app.processed[-1][1] == cid4, r.text)
api.state.mobile["metrics"] = metrics

gwsrc2 = io.open("main/mobile/mobile_gateway.py", encoding="utf-8").read()
check("시계 오차 판정을 게이트웨이가 따로 하지 않는다(규칙이 두 군데면 언젠가 갈린다)",
      "MAX_TX_MS" not in gwsrc2)


# ═══════════════════════════════════════════════════════════════════════════
# bind 해석 — 폰에서 안 닿는 가장 흔한 이유가 여기였다
#
# USB(adb reverse)로는 되는데 tailnet 으로는 안 되던 증상의 원인은 하나였다:
# 게이트웨이가 127.0.0.1 만 듣고 있었다. 사용자가 100.x 주소를 어디서 봐야 하는지
# 모르는 것이 그 설정이 기본값으로 남아 있던 이유다 — 그래서 스스로 찾게 했다.
# ═══════════════════════════════════════════════════════════════════════════
print("\n[bind] tailnet 주소 자동 해석")
_gw = MobileGateway.__new__(MobileGateway)      # __init__ 은 앱을 요구한다


def _bind(cfg, ip="100.111.107.68", reason=""):
    """self_ipv4 를 갈아끼우고 _resolve_bind 를 부른다."""
    import main.mobile.mobile_link as ML
    orig = ML.self_ipv4
    ML.self_ipv4 = lambda override="", timeout=5.0: (ip, reason)
    try:
        return _gw._resolve_bind(cfg)
    finally:
        ML.self_ipv4 = orig


check("'tailscale' 이면 tailnet IPv4 로 편다", _bind({"bind": "tailscale"}) == "100.111.107.68")
check("'auto' 도 같은 뜻", _bind({"bind": "auto"}) == "100.111.107.68")
check("대소문자를 가리지 않는다", _bind({"bind": "Tailscale"}) == "100.111.107.68")
check("직접 적은 주소는 그대로 둔다", _bind({"bind": "100.9.9.9"}) == "100.9.9.9")
check("사설망 주소도 그대로 둔다(사용자 판단을 덮지 않는다)",
      _bind({"bind": "192.168.0.5"}) == "192.168.0.5")
check("기본은 여전히 loopback", _bind({}) == "127.0.0.1")

# ⚠ 여기가 이 함수에서 제일 중요한 줄이다.
for why in ("missing", "stopped", "timeout", "no-ip", "무슨소린지모를값"):
    got = _bind({"bind": "tailscale"}, ip="", reason=why)
    check("Tailscale 을 못 구하면(%s) loopback 으로 물러난다 — **0.0.0.0 이 아니라**" % why,
          got == "127.0.0.1", got)

_src = io.open("main/mobile/mobile_gateway.py", encoding="utf-8").read()
# 문자열 검색으로는 못 잡는다 — docstring 이 0.0.0.0 을 **경고하려고** 언급한다.
# 보고 싶은 것은 "코드가 그 값을 쓰는가" 이므로 docstring 을 뺀 상수만 본다.
import ast as _ast


def _code_strings(src):
    tree = _ast.parse(src)
    docs = set()
    for node in _ast.walk(tree):
        if isinstance(node, (_ast.Module, _ast.ClassDef,
                             _ast.FunctionDef, _ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if body and isinstance(body[0], _ast.Expr) and isinstance(body[0].value, _ast.Constant)                     and isinstance(body[0].value.value, str):
                docs.add(id(body[0].value))
    return [n.value for n in _ast.walk(tree)
            if isinstance(n, _ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


check("**코드가 0.0.0.0 을 값으로 쓰지 않는다**(카페 와이파이에서 그건 사고다)",
      "0.0.0.0" not in _code_strings(_src),
      [v for v in _code_strings(_src) if "0.0.0.0" in v])
check("어떤 주소로 열었는지 기동 로그에 남긴다",
      "tailnet 주소 %s 로 해석" in _src)
check("못 열었으면 **왜인지** 남긴다(설치 안 됨/꺼짐/응답없음을 구분한다)",
      all(k in _src for k in ('"missing"', '"stopped"', '"timeout"', '"no-ip"')))

_lnk = io.open("main/mobile/mobile_link.py", encoding="utf-8").read()
check("tailscale.exe 탐색 규칙이 한 벌뿐이다(두 벌이면 한쪽만 고쳐진다)",
      _lnk.count('os.path.join(base, "Tailscale", "tailscale.exe")') == 1
      and "found = find_exe(" in _lnk)


print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
