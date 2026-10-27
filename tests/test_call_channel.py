# -*- coding: utf-8 -*-
"""전화 채널 Phase A — 발화의 '어디로'와 '아직 유효한가'를 대화 단위로 가른다.

이 층의 실패 모드는 셋이고 전부 **조용하다**:
  ① 세대(gen)가 전역이면 다른 탭·통화의 메시지가 진행 중 발화를 문장 중간에 끊는다.
     증상이 "가끔 말이 끊긴다"라서 재현이 안 되고, 원인이 세대라고 아무도 의심하지 않는다.
  ② 세대만 고치고 interrupt() 를 전역으로 두면 ①이 그대로 남는다 — 두 축이 따로다.
  ③ 직렬화 락이 VoiceSynthesis 인스턴스에 있으면 통화 발화가 데스크톱 발화 뒤에 줄을 선다.
     소리는 결국 나오므로 "느리다"로만 보이고 원인이 락이라는 걸 알 수 없다.
"""
import io
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
# ⚠ 실데이터 격리 — 아래 [6] 은 conversation_events 에 쓰고 mobile_session 은 상태
#   폴더를 만진다. 임시 폴더로 못박아 두지 않으면 진짜 대화 DB 를 건드린다.
_STATE = tempfile.mkdtemp(prefix="mivis-calltest-")
os.environ["MIVIS_STATE_DIR"] = _STATE

from main.app import MivisApp
from main.conversation.conversation_state_tracker import ConversationStateTracker
from main.mobile.mobile_session import MobileSessionStore
from main.speech.voice import VoiceSynthesis, LocalSpeakerSink, CallSink

logging.disable(logging.CRITICAL)
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def bare_app():
    """서비스·설정 초기화 없이 발화 라우팅에 필요한 상태만 세운 MivisApp.

    __init__ 은 config.json 을 읽고 여러 서비스를 준비한다 — 이 층의 순수 로직을
    보는 데 그게 필요 없고, 실제 사용자 설정을 건드릴 이유는 더더욱 없다.
    """
    from collections import defaultdict
    app = MivisApp.__new__(MivisApp)
    app._tts_gen = defaultdict(int)
    app._tts_gen_lock = threading.Lock()
    app._call_sinks = {}
    app._chat_taps = {}
    app._sessions = {}
    app.voice_synthesis = VoiceSynthesis(api_url="http://127.0.0.1:9/tts")
    app.logger = logging.getLogger("test")
    return app


print("\n[1] Sink — 합성과 재생이 갈렸는가")

vs = VoiceSynthesis(api_url="http://127.0.0.1:9/tts")
check("synthesize 가 생겼다(WAV 바이트를 돌려주는 합성)", hasattr(vs, "synthesize"))
check("_speak_engine 은 사라졌다(합성+재생 한 몸)", not hasattr(vs, "_speak_engine"))
check("기본 출구는 이 PC 스피커", isinstance(vs.local_sink, LocalSpeakerSink))
check("직렬화 락이 인스턴스에 남아있지 않다(sink 가 소유)", not hasattr(vs, "_tts_lock"))

got = []
call = vs.register_sink(CallSink("call:t", lambda seq, wav: got.append((seq, len(wav)))))
call.begin()
call.play(b"RIFF" + b"\0" * 60)
call.play(b"RIFF" + b"\0" * 90)
check("CallSink 는 재생하지 않고 조각을 순서대로 넘긴다", got == [(1, 64), (2, 94)], got)
check("출구마다 락이 따로다(통화가 데스크톱 뒤에 줄 서지 않게)",
      call.lock is not vs.local_sink.lock)

call.interrupt()
check("중단은 그 출구에만 — 로컬은 살아 있다",
      call.aborted() and not vs.local_sink.aborted())
check("중단된 출구는 더 이상 받지 않는다", call.play(b"RIFF" + b"\0" * 10) is False)
call.begin()
check("begin() 이 다음 발화를 위해 중단 신호를 지운다", not call.aborted())

vs.unregister_sink("local")
check("기본 스피커는 뗄 수 없다", "local" in vs._sinks)


print("\n[2] 세대(gen) — barge-in 이 대화 안에서만 일어나는가")

app = bare_app()

# 탭 A 가 발화를 시작한다(세대 1)
with app._tts_gen_lock:
    app._tts_gen["A"] += 1
    gen_a = app._tts_gen["A"]
check("A 의 발화는 유효하다", app._gen_alive(gen_a, "A"))

# 탭 B 로 메시지를 보낸다 → B 의 세대만 올라야 한다
with app._tts_gen_lock:
    app._tts_gen["B"] += 1
    gen_b = app._tts_gen["B"]
check("★ B 에 메시지를 보내도 A 의 발화는 살아 있다(예전엔 여기서 끊겼다)",
      app._gen_alive(gen_a, "A"))
check("B 자신의 발화도 유효하다", app._gen_alive(gen_b, "B"))

# 같은 탭에 새 메시지 → barge-in 은 여전히 동작해야 한다
with app._tts_gen_lock:
    app._tts_gen["A"] += 1
check("같은 대화에 새 메시지가 오면 옛 발화는 무효(barge-in 유지)",
      not app._gen_alive(gen_a, "A"))

check("gen=None 은 세대 검사를 건너뛴다(능동발화 경로)", app._gen_alive(None, "A"))


print("\n[3] 라우팅 — 소리가 제 갈 길로 가는가")

app = bare_app()
chunks = []
sink = app.voice_synthesis.register_sink(
    CallSink("call:c1", lambda seq, wav: chunks.append(seq)))
app._call_sinks["c1"] = sink

check("통화 대화의 출구는 통화 sink(→ 폰)", app._sink_for("c1") is sink)
check("일반 대화의 출구는 이 PC 스피커", app._sink_for("desk") is app.voice_synthesis.local_sink)
check("cid 가 없어도 기본 출구로 떨어진다(호출자가 분기하지 않게)",
      app._sink_for(None) is app.voice_synthesis.local_sink)
check("통화 중이어도 데스크톱 대화는 로컬로 나간다",
      app._sink_for("desk") is not sink)


print("\n[4] 정리 — 대화가 사라지면 흔적도 사라지는가")

app._tts_gen["c1"] = 7
app._forget_tts_session("c1")
check("세대 항목이 지워진다(대화를 열고 닫을수록 새는 것 방지)", "c1" not in app._tts_gen)
check("통화 출구가 떨어진다", "c1" not in app._call_sinks)
check("떨어질 때 진행 중 발화도 중단된다", sink.aborted())
check("VoiceSynthesis 등록부에서도 빠진다", "call:c1" not in app.voice_synthesis._sinks)


print("\n[5] 소스 — 전역 축이 남아있지 않은가")

appsrc = app_source()
check("전역 세대 비교가 없다(self._tts_gen != gen)", "self._tts_gen != gen" not in appsrc)
check("인자 없는 전역 중단이 없다", "voice_synthesis.interrupt()" not in appsrc)
check("세대는 cid 로 올린다", "self._tts_gen[cid] += 1" in appsrc)
check("발화 스레드에 cid 가 실려 간다",
      "args=(message, display_text, my_gen, cid)" in appsrc
      and "args=(response, my_gen, cid)" in appsrc)
check("대화 삭제·보관이 TTS 흔적을 치운다", appsrc.count("_forget_tts_session(") >= 3)

vsrc = io.open("main/speech/voice.py", encoding="utf-8").read()
check("synthesize 에 락이 없다(HTTP 는 동시 호출 안전)",
      "def synthesize" in vsrc and "with self._tts_lock" not in vsrc)
_local = LocalSpeakerSink("t")
_local.interrupt()
check("중단된 로컬 출구는 오디오 장치를 건드리지 않고 즉시 물러난다"
      "(예전엔 중단 신호가 쓰기만 하는 죽은 값이었다)",
      _local.play(b"RIFF" + b"\0" * 64) is False)
check("speak 가 sink 를 받되 기본값이 있다(예전 호출자 무변경)",
      "sink: Optional[AudioSink] = None" in vsrc)

print("\n[6] 발화 원문 — 폰이 '실제로 말한 일본어'를 볼 수 있는가")

# 폰 통화 화면은 답변 아래에 **실제로 발화된 일본어**를 적는다(설계서 F-7 'TTS 원문').
# 그 칸은 오래 비어 있었다 — _voice_agent_and_speak 가 voice_agent.generate_stream() 의
# 반환값(일본어 전문)을 받지 않고 버렸기 때문이다. 이 층의 실패 모드 넷:
#   ① 아예 안 실린다          → 원문 칸이 영원히 빈칸(있으나 마나 한 기능).
#   ② 말하지 않은 턴에 실린다  → 폰은 값이 있으면 '발화된 문장'이라 믿는다(거짓말).
#   ③ answer_end 가 두 번 나간다 → 폰 finishLast 는 '마지막 pending 말풍선'을 찾으므로
#      두 번째는 새 말풍선이 되어 같은 답이 두 번 뜬다.
#   ④ 가드·예외로 빠지며 한 번도 안 나간다 → 말풍선이 'pending' 인 채 굳는다.


class FakeSink:
    name = "fake"


class FakeVS:
    """합성하지 않고 '무엇을 말했는지'만 적어 두는 음성 합성 대역."""
    local_sink = FakeSink()

    def __init__(self):
        self.spoken = []

    def interrupt(self, sink=None):
        pass

    def speak(self, text, async_mode=False, emotion=None, sink=None):
        self.spoken.append(text)


class StubAgent:
    """일본어 문장을 흘리는 음성 에이전트 대역.

    full 은 generate_stream 의 **반환값**(정제 전 전문)이다 — 실제로 발화된 것과
    다를 수 있다는 사실 자체가 이 검사의 대상이다.
    """

    def __init__(self, sentences, full="", boom=False):
        self.sentences, self.full, self.boom = sentences, full, boom

    def generate_stream(self, user_message="", answer="", on_sentence=None, situation=""):
        for s in self.sentences:
            on_sentence(s)
        if self.boom:
            raise RuntimeError("스트리밍이 중간에 끊겼다")
        return self.full


def agent_app(tracker=None):
    a = bare_app()
    a.voice_synthesis = FakeVS()
    a.tts_enabled = True
    a.state_tracker = tracker
    a._push_visualize = lambda *x, **k: None
    return a


def run_agent(app, cid, agent, answer_end_text="답변", row=None, gen=None):
    """음성 에이전트를 한 번 돌리고 통화 스트림으로 나간 것을 돌려준다.

    answer_end 는 감싼 함수의 finally 에서 **이 스레드로** 나가므로 반환 직후 이미 다 있다.
    """
    taps = []
    app._chat_taps[cid] = lambda kind, data: taps.append((kind, data))
    app.voice_agent = agent
    app._voice_agent_and_speak("질문", "답변", gen, cid,
                               answer_end_text=answer_end_text, ai_row_id=row)
    return taps


def ends_of(taps):
    return [d for k, d in taps if k == "answer_end"]


def wait_for(pred, sec=2.0):
    """소비자(발화) 스레드를 기다린다 — 고정 sleep 은 느린 기계에서 깜빡인다."""
    t0 = time.time()
    while time.time() - t0 < sec:
        if pred():
            return True
        time.sleep(0.01)
    return False


tr = ConversationStateTracker(db_path=str(Path(_STATE) / "call.db"))
cid_j = tr.create_conversation("통화")
tr.track_user_message(cid_j, "안녕")
row = tr.track_ai_message(cid_j, "안녕하세요[emotion:happy]")
check("track_ai_message 가 방금 넣은 행 id 를 준다(그 답변을 나중에 정확히 집으려고)",
      isinstance(row, int) and row > 0, row)

app = agent_app(tr)
taps = run_agent(app, cid_j,
                 StubAgent(["こんにちは。", "元気ですか。"], "こんにちは。元気ですか。"),
                 answer_end_text="안녕하세요", row=row)
ends = ends_of(taps)
check("★ answer_end 에 발화된 일본어가 실린다(예전엔 반환값을 통째로 버렸다)",
      len(ends) == 1 and ends[0].get("jp") == "こんにちは。 元気ですか。", taps)
check("한국어 전문은 그대로 간다", ends and ends[0].get("text") == "안녕하세요", ends)
check("발화 원문이 실제로 합성한 문자열과 글자까지 같다(따로 만들면 화면과 소리가 어긋난다)",
      wait_for(lambda: app.voice_synthesis.spoken)
      and app.voice_synthesis.spoken == [ends[0]["jp"]], app.voice_synthesis.spoken)

meta = json.loads(tr.conn.execute(
    "SELECT metadata FROM conversation_events WHERE id=?", (row,)).fetchone()["metadata"])
check("저장본에도 남는다(재접속·재시작 뒤에도 원문이 보이게)",
      meta.get("speech_jp") == "こんにちは。 元気ですか。", meta)
check("원래 metadata 를 밀어내지 않는다(병합이지 치환이 아니다)", meta.get("length"), meta)

store = MobileSessionStore(SimpleNamespace(
    app=SimpleNamespace(state_tracker=tr), calls=None,
    state_dir=lambda: _STATE, registry={}))
items = store.restore(cid_j, 2)["restored"]
check("★ 복원이 그 원문을 jp 로 돌려준다(예전엔 언제나 null 이었다)",
      [i["jp"] for i in items] == [None, "こんにちは。 元気ですか。"], items)
check("사용자 말풍선의 jp 는 null(폰이 한 말을 일본어로 옮긴 적이 없다)",
      items[0]["who"] == "me" and items[0]["jp"] is None, items[0])

row2 = tr.track_ai_message(cid_j, "두번째 답")
ends = ends_of(run_agent(agent_app(tr), cid_j,
                         StubAgent([], "만들긴 했지만 한 문장도 못 넘겼다"),
                         answer_end_text="두번째 답", row=row2))
check("★ 한 문장도 발화하지 않은 턴의 jp 는 null(빈 문자열도 한국어도 아니다)",
      len(ends) == 1 and ends[0]["jp"] is None, ends)
check("말하지 않은 턴은 저장본에도 원문을 남기지 않는다",
      "speech_jp" not in json.loads(tr.conn.execute(
          "SELECT metadata FROM conversation_events WHERE id=?",
          (row2,)).fetchone()["metadata"]))

ends = ends_of(run_agent(agent_app(tr), cid_j, StubAgent(["おはよう。"], "", boom=True),
                         answer_end_text="세번째 답"))
check("★ 스트리밍이 중간에 터져도 그때까지 말한 것은 남는다(반환값은 '' 였다)",
      len(ends) == 1 and ends[0]["jp"] == "おはよう。", ends)

app_b = agent_app(tr)
app_b._tts_gen[cid_j] = 5                      # 이미 다음 메시지가 와 있다
ends = ends_of(run_agent(app_b, cid_j, StubAgent(["こんばんは。"], "こんばんは。"),
                         answer_end_text="네번째 답", gen=1))
check("barge-in 으로 버려진 발화는 원문에 없다(소리가 안 났으니 원문도 없다)",
      len(ends) == 1 and ends[0]["jp"] is None, ends)

app_g = agent_app(tr)
app_g.tts_enabled = False
ends = ends_of(run_agent(app_g, cid_j, StubAgent(["ね。"], "ね。"),
                         answer_end_text="다섯번째 답"))
check("★ 가드로 빠져나가도 answer_end 는 나간다(안 나가면 말풍선이 pending 으로 굳는다)",
      len(ends) == 1 and ends[0]["jp"] is None, ends)

taps = run_agent(agent_app(tr), cid_j, StubAgent(["やあ。"], "やあ。"), answer_end_text=None)
check("데스크톱 경로(answer_end_text 없음)는 스트림에 아무것도 흘리지 않는다"
      "(그 턴의 answer_end 는 호출자가 이미 보냈다)", taps == [], taps)


print("\n[7] 턴 한 바퀴 — answer_end 가 정확히 한 번 나가는가")

# ③(두 번 나감)과 ④(한 번도 안 나감)는 위 단위 검사로는 못 잡는다. 갈림길이
# _llm_chat_thread 에 있기 때문이다 — 음성 에이전트가 도는 턴에서는 그 스레드가
# answer_end 를 보내고, 아닌 턴에서는 여기서 보낸다. 둘 중 하나만이어야 한다.


class TurnGui:
    def push_js(self, *a, **k): pass
    def set_thinking(self, v, cid=None): pass
    def finish_last_message(self, cid=None): pass
    def start_mivis_message_streaming(self, cid=None): pass
    def append_to_last_message(self, chunk, cid=None): pass
    def add_mivis_message(self, m, conversation_id=None): pass


class TurnLLM:
    last_error = None

    def chat_stream(self, message, on_chunk=None, **kw):
        on_chunk("안녕하세요[emotion:happy] ")
        on_chunk("반갑습니다.")
        return "안녕하세요[emotion:happy] 반갑습니다."


def turn_app(voice_agent_on):
    """_llm_chat_thread 한 바퀴를 돌리는 데 필요한 표면만 세운다."""
    tracker = ConversationStateTracker(
        db_path=str(Path(_STATE) / ("turn%d.db" % time.time_ns())))
    cid = tracker.create_conversation("통화")
    a = agent_app(tracker)
    a.voice_agent = StubAgent(["こんにちは。"], "こんにちは。")
    a.gui = TurnGui()
    a.llm_client = TurnLLM()
    a._active_cid = cid
    a.config = {"tts": {"voice_agent": voice_agent_on}}
    a.followup_analyzer = None
    a.utterance_engine = None
    a._session = lambda c: {"history": [], "turn_tools": []}
    a._trace_begin = a._trace = a._trace_end = lambda *x: None
    a._suffix_blocks = lambda c: {"belief": "", "intention": ""}
    a._turn_tool_exclude = lambda c: True
    a._push_step = lambda *x, **k: None
    a._breadcrumb = lambda *x, **k: None
    a._extract_beliefs_async = lambda *x: None
    a._with_route_keys = lambda t: t
    a._push_bdi_update = lambda c: None
    return a, tracker, cid


for _on, _label in ((True, "음성 에이전트가 도는 턴"), (False, "일본어를 말하지 않는 턴")):
    a, tracker, cid = turn_app(_on)
    seen = []
    a._chat_taps[cid] = lambda kind, data: seen.append((kind, data))
    a._llm_chat_thread("안녕", cid)
    wait_for(lambda: ends_of(seen))
    e = ends_of(seen)
    check("★ %s: answer_end 는 정확히 한 번 (두 번이면 폰에 같은 답이 두 번 뜬다)"
          % _label, len(e) == 1, seen)
    if _on:
        check("   그 한 번에 일본어 원문이 실려 있다", e and e[0].get("jp") == "こんにちは。", e)
    else:
        check("   일본어를 안 만든 턴은 jp 가 null 이다(키를 빼지 않고 null 로 말한다)",
              e and "jp" in e[0] and e[0]["jp"] is None, e)

appsrc = app_source()
check("음성 에이전트의 반환값을 더는 버리지 않는다",
      "self.voice_agent.generate_stream(user_message, answer, on_sentence=on_sentence)"
      not in appsrc)
check("answer_end 를 누가 보낼지 한 곳에서 갈린다(_jp_by_agent)",
      "if not _jp_by_agent:" in appsrc)


print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
