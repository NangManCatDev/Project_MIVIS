# -*- coding: utf-8 -*-
"""전체 감사(2026-10-27) 뒤 '고치지 않은 것'으로 남겼던 결함의 회귀 시험(본체).

  · 음성: 재생 레벨을 다시 보낸다, 서버 위임이 꺼져 있으면 바로 무음, 주소 정규식은 ASCII 만,
    데스크톱 STT 는 반복마다 보정하지 않고 스피커 재생 중엔 듣지 않으며 루프가 둘이 되지 않는다.
  · '생각 중'은 대화별로 센다 — 먼저 끝난 턴이 다른 탭의 표시를 풀지 않는다.
  · 예약 알림은 실제로 전해졌을 때만 '알렸음'으로 남긴다.
  · BDI 재개는 한도를 보고 run 을 띄운다.
  · AI 브라우저는 한 번에 한 주체 — 사람 턴이 백그라운드를 앞지르고, 밀려난 쪽은 그걸 안다.
  · 통화 스트림 이벤트가 턴 예산을 채운다. Anthropic 경로는 도구를 여러 라운드 이어 쓴다.
  · 메인 대화는 기동 때마다 '가장 최근 대화'로 바뀌지 않는다.
"""
import io
import math
import os
import struct
import sys
import tempfile
import threading
import time
import wave
from types import SimpleNamespace as NS

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:220]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()
SRC = app_source()

# ═══ 음성 ═══════════════════════════════════════════════════════════════════
print("=== 발화 글 정리 ===")
from main.speech.speech_text import clean_for_speech as cfs

check("공백 없는 일본어 문장을 주소와 함께 지우지 않는다",
      cfs("「https://example.com」を開いてね。次はこれ。") == "「 」を開いてね。次はこれ。", cfs("「https://example.com」を開いてね。次はこれ。"))
check("CJK 글자에 바로 붙은 주소도 지운다", "https" not in cfs("詳しくはhttps://ex.com/a?b=1を見て"))
check("한국어 사이 주소", cfs("주소는 https://a.b/c 입니다") == "주소는 입니다")
check("낱말 속 밑줄은 그대로", cfs("snake_case_word 그대로") == "snake_case_word 그대로")

print("=== 재생 레벨·무음 ===")
from main.speech.voice import LocalSpeakerSink, VoiceSynthesis, VoiceRecognition

buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000)
    w.writeframes(b"".join(struct.pack("<hh", v, v) for v in
                           (int(9000 * math.sin(i / 7) * (i / 16000)) for i in range(16000))))
env = LocalSpeakerSink._envelope(buf.getvalue(), 25)
check("WAV(스테레오 16bit) → 25ms 창 레벨", env is not None and len(env) == 40 and max(env) <= 1.0, len(env or []))
check("PCM 이 아니면 None(재생만 하고 레벨은 없다)", LocalSpeakerSink._envelope(b"not a wav", 25) is None)
vs = VoiceSynthesis(use_api_server=False)
got = []
vs.set_level_callback(got.append)
check("이 PC 스피커에 레벨 송신이 꽂혀 있다", vs.local_sink.level_cb == vs._emit_level)
t0 = time.monotonic()
r = vs.speak("안녕", async_mode=False)
check("서버 위임이 꺼져 있으면 바로 무음(초기화·90초 대기 없음)", r is False and time.monotonic() - t0 < 1.0)
vs.local_sink._level(0.0, True)
check("끝·중단 때 0 을 강제로 보낸다", got == [0.0], got)
vsrc = read("main/speech/voice.py")
check("재생 루프가 재생 위치로 레벨을 찾고 끝에 0 을 보낸다",
      "get_pos()" in vsrc and "self._level(0.0, True)" in vsrc)

print("=== 데스크톱 STT ===")


class _Mic:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Rec:
    dynamic_energy_threshold = False

    def listen(self, src, timeout, phrase_time_limit):
        time.sleep(0.03)
        return "aud"

    def recognize_google(self, a, language):
        return "말"

    def adjust_for_ambient_noise(self, *a, **k):
        raise AssertionError("반복마다 다시 보정했다")


vr = VoiceRecognition()
vr.recognizer, vr.microphone = _Rec(), _Mic()
heard = []
vr.set_callback(heard.append)
pause = [True]
vr.should_pause = lambda: pause[0]
vr.start_listening()
time.sleep(0.3)
check("스피커 재생 중엔 듣지 않는다(자기 목소리 재인식 방지)", heard == [])
pause[0] = False
time.sleep(0.3)
check("재생이 끝나면 다시 듣는다 — 반복마다 보정하지 않는다", len(heard) > 0 and vr.recognizer.dynamic_energy_threshold)
first = vr._recognition_thread
vr.stop_listening()
vr.start_listening()
time.sleep(0.3)
check("끄고 바로 켜도 옛 루프는 빠진다(마이크를 두 루프가 다투지 않음)", not first.is_alive())
vr.stop_listening()
time.sleep(0.15)
check("앱이 STT 에 스피커 재생 여부를 꽂는다",
      "should_pause = self._local_tts_playing" in SRC and "local_sink, \"playing\"" in SRC)

# ═══ 생각 중 ═════════════════════════════════════════════════════════════════
print("=== 생각 중 ===")
from main.gui.ws_gui import MivisWsGUI

g = MivisWsGUI.__new__(MivisWsGUI)
g._thinking_cids, g._thinking_lock = set(), threading.Lock()
sent = []
g._send = lambda *a: sent.append(a[:2])
g.set_thinking(True, "A"); g.set_thinking(True, "B"); g.set_thinking(False, "A")
check("A 가 끝나도 B 가 돌면 '끝'을 보내지 않는다", sent == [("setThinking", True), ("setThinking", True)], sent)
g.set_thinking(False, "B")
check("마지막 턴이 끝나야 끈다", sent[-1] == ("setThinking", False) and g.is_thinking is False)
check("턴 스레드는 어느 출구로 끝나든 자기 몫을 끈다",
      "self.gui.set_thinking(False, cid)" in SRC and "self.gui.set_thinking(True, cid)" in SRC)

# ═══ 예약 알림 ═══════════════════════════════════════════════════════════════
print("=== 예약 알림 ===")
from main.conversation.utterance_decision_engine import (UtteranceRequest, UtteranceDecisionEngine,
                                                          DecisionResult, UtteranceDecisionResult)

eng = UtteranceDecisionEngine.__new__(UtteranceDecisionEngine)
eng.processed_keys, eng.max_retry_count = set(), 3
eng._record = lambda *a, **k: None
eng.on_utterance_callback = lambda req, msg: None
eng.state_tracker = NS(track_ai_message=lambda *a: None)
eng.active_cid_getter = None
eng.last_utterance_time = None
done = []
mk = lambda key: UtteranceRequest("event", "normal", key, 60, {"message": "m", "conversation_id": "c"},
                                  on_done=lambda d, why: done.append((key, d, why)))
eng._decide = lambda r: DecisionResult(result=UtteranceDecisionResult.DENY, reason="quiet_mode")
eng._process_request(mk("k1"))
eng._decide = lambda r: DecisionResult(result=UtteranceDecisionResult.ALLOW)
eng._process_request(mk("k2"))
eng.request_queue = NS(put=lambda r: None)
eng.request_utterance(mk("k2"))
check("막히면 '못 전함', 전하면 '전함', 중복은 '못 전함' — 결과를 한 번씩 알린다",
      done == [("k1", False, "quiet_mode"), ("k2", True, ""), ("k2", False, "duplicate")], done)

from main.features import scheduler as S

clock = {"now": __import__("datetime").datetime(2026, 10, 27, 9, 0)}
d = tempfile.mkdtemp()
sch = S.TaskScheduler(os.path.join(d, "t.json"), lambda t: ("결과", False), now=lambda: clock["now"])
t = sch.add("감시", "p", S.normalize_schedule("daily", "10:00", ""), "when_condition")
sch.run_task(t["id"], manual=True)
check("실행만으로는 '알렸음'이 남지 않는다", sch.get(t["id"])["last_notified"] is None)
sch.mark_notified(t["id"])
check("전해졌다고 들으면 그때 남긴다", sch.get(t["id"])["last_notified"] == "2026-10-27 09:00")
check("스케줄러에는 '알렸는가'를 늘 False 로 주고, 전달은 on_done 으로 기록",
      "run_fn=self._run_scheduled_task_for_scheduler" in SRC and "on_done=_done" in SRC
      and "sch.mark_notified(task_id)" in SRC)

# ═══ BDI 재개 ════════════════════════════════════════════════════════════════
print("=== BDI 재개 ===")
from main.bdi.store import IntentionStore
from main.bdi.tools import register_intention_tools, MAX_ACTIVE
from main.llm.llm_client import LLMClient


class _L(LLMClient):
    def initialize(self):
        return True


from main.conversation.conversation_state_tracker import ConversationStateTracker

_tr0 = ConversationStateTracker(os.path.join(d, "s.db"))      # 의도 저장소는 state.db 의 대화 표를 함께 쓴다
store = IntentionStore(os.path.join(d, "s.db"))
store.migrate()
lc = _L(api_key="x", model="m")
started = []
register_intention_tools(lc, store, get_cid=lambda: "c1", start_run=lambda it: started.append(it.id) or True)
a = store.create("c1", "논문 찾기", status="suspended", source="tool", capability="research")
res = lc._execute_function("resume_intention", {"id": a.id})
check("재개하면 run 을 띄운다(active 인데 도는 run 이 없는 의도가 생기지 않게)", started == [a.id], res)
for i in range(MAX_ACTIVE):
    store.create("c1", "할 일 %d" % i, status="active", source="tool")
b = store.create("c1", "특허 찾기", status="suspended", source="tool")
res = lc._execute_function("resume_intention", {"id": b.id})
check("한도가 차 있으면 재개하지 않는다", store.get(b.id).status == "suspended" and "한도" in res, res)
check("규칙 재개·복구 창도 한도를 보고 run 을 띄운다",
      "if target is not None and _has_room():" in SRC and "_rerun(target.id)" in SRC
      and "if sw and _has_room():" in SRC and "_rerun(rid)" in SRC)

# ═══ AI 브라우저 임대 ════════════════════════════════════════════════════════
print("=== AI 브라우저 ===")
import main.llm.agent_tools as AT

AT._BrowserLease.IDLE_SEC, AT._BrowserLease.WAIT_SEC = 0.6, 3.0
L = AT._BROWSER
log = []


def _bg():
    with L.use(True):
        AT._browser_mine("https://bg/a")
    time.sleep(0.3)
    with L.use(True):
        log.append(("bg-taken-over", AT._browser_taken_over()))
    AT.release_browser()


def _fg():
    time.sleep(0.1)
    t1 = time.monotonic()
    with L.use(False):
        AT._browser_mine("https://fg/b")
        log.append(("fg-wait", time.monotonic() - t1 < 0.2))
    time.sleep(0.4)
    AT.release_browser()


x, y = threading.Thread(target=_bg), threading.Thread(target=_fg)
x.start(); y.start(); x.join(); y.join()
check("사람 턴은 백그라운드 주인을 바로 앞지른다", ("fg-wait", True) in log, log)
check("밀려난 쪽은 화면이 자기 페이지가 아님을 안다", ("bg-taken-over", True) in log, log)
order = []


def _hold(name, hold):
    with L.use(True):
        order.append(name)
        time.sleep(hold)
    AT.release_browser()


x = threading.Thread(target=_hold, args=("A", 0.4)); y = threading.Thread(target=_hold, args=("B", 0.05))
x.start(); time.sleep(0.05); y.start(); x.join(); y.join()
check("백그라운드끼리는 순서대로(겹쳐 쓰지 않는다)", order == ["A", "B"], order)
asrc = read("main/llm/agent_tools.py")
check("앱 전체에 하나뿐이던 마지막 URL 이 없어졌다", '_state["url"]' not in asrc and "page_url, text, q)" in asrc)
check("턴·예약·BDI run 이 끝날 때 브라우저를 놓는다", SRC.count("release_browser()") >= 3)

# ═══ 통화 계측 ═══════════════════════════════════════════════════════════════
print("=== 통화 계측 ===")
from main.mobile.call_session import CallSession
from main.mobile.mobile_metrics import MetricsStore

ms = MetricsStore()
cs = CallSession("call1", "cidA", "t")
cs.observer = lambda kind, data: ([] if kind in ("user_said",) else
                                  (ms.observe_event(cs.cid, kind, data), ms.to_events(cs.cid))[1])
ms.begin_turn("cidA", "t1")
for k, dd in [("user_said", {"turn_id": "t1"}), ("answer_start", {}), ("audio", {"seq": 1}),
              ("answer_end", {"text": "a", "jp": None})]:
    cs.emit(k, **dd)
kinds = [e["kind"] for _, e in cs._log]
check("첫 오디오에서 턴 예산을 닫아 같은 스트림으로 내보낸다", "turn_budget" in kinds
      and kinds.index("turn_budget") == kinds.index("audio") + 1, kinds)
check("게이트웨이가 통화마다 관찰자를 꽂는다(여는 것은 say·listen 만)",
      "calls.observer_factory = _metrics_observer" in read("main/mobile/mobile_gateway.py")
      and "session.observer = self.observer_factory(session)" in read("main/mobile/call_session.py"))

# ═══ Anthropic 도구 라운드 ═══════════════════════════════════════════════════
print("=== Anthropic 도구 라운드 ===")
from main.llm.llm_client import AnthropicLLMClient


class _Stream:
    def __init__(self, msg, texts):
        self.msg, self.texts = msg, texts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def text_stream(self):
        return iter(self.texts)

    def get_final_message(self):
        return self.msg


script = [
    (["찾아볼게요. "], [NS(type="text", text="찾아볼게요. "), NS(type="tool_use", id="t1", name="open_web_page", input={})]),
    ([], [NS(type="tool_use", id="t2", name="read_web_page", input={"query": "q"})]),
    (["결과입니다."], [NS(type="text", text="결과입니다.")]),
]
calls = []


class _Msgs:
    def stream(self, **kw):
        calls.append(kw)
        texts, content = script[len(calls) - 1]
        return _Stream(NS(content=content), texts)


ac = AnthropicLLMClient.__new__(AnthropicLLMClient)
ac.client, ac.model, ac.api_calls, ac.conversation_history, ac.few_shot = NS(messages=_Msgs()), "m", 0, [], []
ac.last_error = ac.last_error_message = None
ac._effective_system_prompt = lambda a, b: "sys"
ac._allowed_names = lambda g, e: None
ac._defs_for = lambda g, e: [{"name": "open_web_page", "description": "d", "parameters": {}}]
ran = []
ac._execute_function = lambda n, a, allowed=None, background=False, status=None: (ran.append(n), "r")[1]
ac._remember_into = lambda h, r, m: h.append({"role": r, "content": m})
out = ac.chat_stream("질문", max_output_tokens=900, model="mm")
check("둘째 라운드의 도구도 실행하고 최종 답을 받는다",
      out == "결과입니다." and ran == ["open_web_page", "read_web_page"], (out, ran))
check("model·max_output_tokens 를 따른다", calls[0]["model"] == "mm" and calls[0]["max_tokens"] == 900)

# ═══ 메인 대화 ═══════════════════════════════════════════════════════════════
print("=== 메인 대화 ===")
from main.conversation.conversation_state_tracker import ConversationStateTracker

tr = ConversationStateTracker(os.path.join(d, "c.db"))
m1 = tr.create_conversation("메인")
m2 = tr.create_conversation("탭")
tr.set_main_conversation(m1)
tr.set_archived(m2, False)          # 보관소에서 다시 열기 = updated_at 이 오른다
check("다시 연 대화가 '가장 최근'이 돼도 메인 기록은 그대로", tr.list_conversations()[0]["id"] == m2
      and tr.get_main_conversation() == m1)
tr.close()
check("기동은 저장된 메인을 먼저 본다",
      "saved_main = self.state_tracker.get_main_conversation()" in SRC
      and "self.state_tracker.set_main_conversation(self._default_cid)" in SRC)

# ═══ Live2D ══════════════════════════════════════════════════════════════════
print("=== Live2D ===")
l2d = read("main/static/live2d.js")
check("캔버스를 다른 대화로 옮기면 감정 감시도 옮긴다",
      "watchEmotion(stage);" in l2d and "state.emoObs.disconnect()" in l2d)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
