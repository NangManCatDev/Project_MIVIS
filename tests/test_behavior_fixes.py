# -*- coding: utf-8 -*-
"""전체 감사(2026-10-27) 2차 — '틀리게 동작하던 것'의 회귀 시험(백엔드).

  · 일정: 시간대 없는 조회 창은 로컬 시각, 진행 중·여러 날 일정도 겹치면 넣는다. 일정 요약은 매 턴 새로.
  · 위치: 좌표를 못 얻은 기본 주소를 (0,0) 위치로 돌려주지 않는다.
  · 선제 발화: 그 요청의 대화에 기록한다(앞 탭 아님).
  · LLM 교체: 초기화가 성공한 것만 바꿔 끼우고, 옛 것은 진행 중인 호출이 끝난 뒤 닫는다.
    후속질문은 공유 클라이언트의 system_prompt 를 바꿔치기하지 않는다. 지난 실패 사유는 지운다.
  · 통화: 스트림은 연결마다 커서(나눠 갖지 않음·끝 신호는 모두에게), 끊거나 끼어들면 남은 말 무효,
    끼어들기 판정은 조각 길이와 무관(홀수 바이트), 토큰 비교는 bytes.
  · 예약: 켜 둔 채 절전했다 깨도 너무 늦은 실행은 건너뛴다.
  · BDI: 다른 대상의 '그만'은 작업을 지우지 않는다. 취소·예산은 도구 사이에서도 듣는다.
"""
import sys
import threading
from datetime import datetime, timedelta

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:220]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()

# ═══ 일정 ═══════════════════════════════════════════════════════════════════
print("=== 일정 ===")
from main.integrations.calendar_service import CalendarService

cs = CalendarService.__new__(CalendarService)
cs.lock = threading.Lock()
day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
iso = lambda d: d.astimezone().isoformat()
cs.events_cache = [
    {"id": "a", "start": {"dateTime": iso(day.replace(hour=8, minute=30))},
     "end": {"dateTime": iso(day.replace(hour=9, minute=30))}},
    {"id": "b", "start": {"dateTime": iso(day.replace(hour=14))},
     "end": {"dateTime": iso(day.replace(hour=15))}},
    {"id": "c", "start": {"dateTime": iso(day + timedelta(days=1, hours=7))},
     "end": {"dateTime": iso(day + timedelta(days=1, hours=8))}},
    {"id": "allday", "start": {"date": day.strftime("%Y-%m-%d")},
     "end": {"date": (day + timedelta(days=1)).strftime("%Y-%m-%d")}},
    {"id": "running", "start": {"dateTime": iso(day - timedelta(hours=2))},
     "end": {"dateTime": iso(day + timedelta(hours=1))}},
]
got = {e["id"] for e in cs.get_events(day, day.replace(hour=23, minute=59, second=59))}
check("시간대 없는 '내일' 창(로컬)에 08:30·14:00 이 든다", {"a", "b"} <= got, got)
check("다음날 07:00 은 끼지 않는다(UTC 로 보면 9시간 밀려 끼었다)", "c" not in got, got)
check("종일 일정은 그 날 로컬 자정부터", "allday" in got, got)
check("자정을 넘어 진행 중인 일정도 겹치면 넣는다", "running" in got, got)

app_src = app_source()
check("일정 요약은 매 턴 붙는 블록이다(LLM 초기화 때 박지 않는다)",
      '"calendar":  self._format_calendar_block()' in app_src
      and "_add_calendar_context_to_prompt" not in app_src)
check("캘린더를 다시 붙이면 길찾기도 새 것을 본다",
      "self.transport_service.calendar_service = self.calendar_service" in app_src)

# ═══ 위치 ═══════════════════════════════════════════════════════════════════
print("=== 위치 ===")
import tempfile, os
from main.integrations.location_service import LocationService

d = tempfile.mkdtemp()
ls = LocationService(db_path=os.path.join(d, "s.db"), default_location="서울시청")
ls.use_gps = False
loc, _acc, why = ls.get_current_location()
check("좌표를 모르는 기본 주소를 (0,0) 위치로 돌려주지 않는다", loc is None, (loc, why))
check("그 결과를 캐시하지 않는다(지오코더 있는 다음 호출이 다시 시도)", not ls._current_location_cache)


class _Geo:
    def __init__(self):
        from main.integrations.location_service import LocationDTO, LocationSource, ConfidenceLevel
        self.hit = LocationDTO(lat=37.56, lng=126.97, address="서울시청",
                               source=LocationSource.GPS, accuracy_level=ConfidenceLevel.HIGH) \
            if "accuracy_level" in LocationDTO.__dataclass_fields__ else None

    def address_to_coords(self, a):
        return self.hit


g = _Geo()
if g.hit is not None:
    loc2, _a, _w = ls.get_current_location(g)
    check("지오코더가 있으면 좌표를 얻는다", loc2 is not None and loc2.lat == 37.56)
    check("지오코더 캐시 객체를 바꾸지 않는다(사본)", g.hit.source.name == "GPS", g.hit.source)

# ═══ 선제 발화 귀속 ═══════════════════════════════════════════════════════════
print("=== 선제 발화 ===")
ude = read("main/conversation/utterance_decision_engine.py")
check("선제 발화는 요청의 conversation_id 로 기록한다",
      '.get("conversation_id")' in ude and "active_cid_getter" in ude)
check("후속질문 요청에 이번 턴의 대화를 싣는다",
      'followup_request.context.setdefault("conversation_id", cid)' in app_src)

# ═══ LLM 교체 ═══════════════════════════════════════════════════════════════
print("=== LLM 교체 ===")
from main.app import MivisApp


class _FakeClient:
    made = []

    def __init__(self, ok):
        self.ok, self.system_prompt, self.few_shot = ok, "", []
        self.function_definitions, self.functions = [], {}
        self.retired = threading.Event()
        _FakeClient.made.append(self)

    def initialize(self):
        return self.ok

    def retire(self):
        self.retired.set()


import main.app as _appmod

a = MivisApp.__new__(MivisApp)
a.config = {"llm": {"provider": "openai", "api_key": "k", "model": "m"}}
a.gui = None
a.logger = __import__("logging").getLogger("t")
a.calendar_service = None
for _n in ("_load_system_prompt", "_wrap_system_prompt", "_user_call", "_character_honorific",
           "_emotion_tag_instruction", "_load_character_few_shot", "_register_calendar_functions",
           "_register_transport_functions", "_register_agent_tools", "_register_health_tools",
           "_register_intention_tools", "_register_schedule_tools", "_register_service_check_tool",
           "_register_daily_tools"):
    setattr(a, _n, (lambda *x, **k: "") if _n != "_load_character_few_shot" else (lambda *x, **k: []))
old = _FakeClient(True)
a.llm_client = old
_orig = _appmod.create_llm_client
try:
    _appmod.create_llm_client = lambda *x, **k: _FakeClient(False)
    r1 = a._initialize_llm(show_message=False)
    check("초기화에 실패한 새 클라이언트는 끼우지 않는다(쓰던 것을 그대로)", r1 is False and a.llm_client is old)
    check("실패했을 때 쓰던 것을 닫지 않는다", not old.retired.is_set())
    _appmod.create_llm_client = lambda *x, **k: _FakeClient(True)
    r2 = a._initialize_llm(show_message=False)
    check("성공하면 바꿔 끼우고 True", r2 is True and a.llm_client is not old)
    check("옛 것은 뒤에서 retire 한다", old.retired.wait(3))
finally:
    _appmod.create_llm_client = _orig

from main.conversation.followup_analyzer import FollowupAnalyzer


class _CompleteOnly:
    system_prompt = "캐릭터"

    def __init__(self):
        self.calls = []

    def complete(self, sp, uc, max_tokens=300, **k):
        self.calls.append(sp)
        return "다음으로 갈까요?"

    def chat(self, *_a, **_k):
        raise AssertionError("chat() 은 쓰지 않는다")


cc = _CompleteOnly()
fa = FollowupAnalyzer({"proactive": {"followup": {"use_llm_analysis": True}}}, llm_client=lambda: cc)
msg = fa._generate_followup_message("논문 찾아줘", "세 편을 찾았어요.", [])
check("후속질문은 complete 로(공유 system_prompt 를 바꿔치기하지 않는다)",
      msg == "다음으로 갈까요?" and cc.system_prompt == "캐릭터" and len(cc.calls) == 1, (msg, cc.calls))
check("클라이언트를 함수로 받아 설정 저장 뒤 새 것을 쓴다", "llm_client=lambda: self.llm_client" in app_src)

llm_src = read("main/llm/llm_client.py")
check("OpenAI·Anthropic 경로도 시작할 때 지난 실패 사유를 지운다",
      llm_src.count("self.last_error = self.last_error_message = None") >= 2)
check("앞부분이 흐른 뒤 실패해도 말풍선을 마감한다",
      app_src.count("if streaming_started[0]:\n                        self.gui.finish_last_message(cid)") >= 1
      and "self.gui.finish_last_message(cid)\n                    except Exception:" in app_src)

# ═══ 통화 ═══════════════════════════════════════════════════════════════════
print("=== 통화 스트림 ===")
from main.mobile.call_session import CallSession

s = CallSession("c1", "cid1", "t")
s.emit("text", t="안녕")
s.emit("audio", seq=1)
a1 = s.wait_events(0, 0)
a2 = s.wait_events(0, 0)
check("두 연결이 같은 이벤트를 각자 다 받는다(나눠 갖지 않는다)",
      [e["kind"] for _, e in a1] == ["text", "audio"] and a1 == a2, (a1, a2))
check("커서 뒤부터 받는다(Last-Event-ID 재개)", [q for q, _ in s.wait_events(1, 0)] == [2])
s.close_stream()
check("닫히면 남은 것을 먼저 주고", len(s.wait_events(0, 0)) == 2)
check("다 받은 연결에는 끝(None)", s.wait_events(2, 0) is None)
gw = read("main/mobile/mobile_gateway.py")
check("SSE 에 id: 를 붙이고 last-event-id 를 읽는다", '"id: %d\\nevent:' in gw and "last-event-id" in gw)

print("=== 끊기·끼어들기 ===")
cs_src = read("main/mobile/call_session.py")
check("통화를 끊으면 그 대화의 세대를 올린다(남은 답이 PC 스피커로 나가지 않게)",
      "app._bump_tts_gen(session.cid)" in cs_src)
check("끼어들면 세대를 올려 다음 문장도 버린다", "mivis_app._bump_tts_gen(session.cid)" in gw)

from collections import defaultdict
b = MivisApp.__new__(MivisApp)
b._tts_gen, b._tts_gen_lock = defaultdict(int), threading.Lock()
b._tts_gen["x"] = 3
b._bump_tts_gen("x")
check("_bump_tts_gen 뒤 옛 세대는 무효", not b._gen_alive(3, "x") and b._gen_alive(4, "x"))

print("=== 끼어들기 판정 ===")
import math, struct
from main.mobile.mobile_vad import SpeechGate


def tone(amp, n):
    return b"".join(struct.pack("<h", int(amp * 32767 * math.sin(i / 7.0))) for i in range(n))


echo = tone(0.0016 * 1.41, 16000)                # 잔향 수준(RMS 0.0016) 1초
gate = SpeechGate(rms=0.01, frames=2)
fired = False
pos = 0
for size in (1223, 1228, 749) * 20:
    if pos >= len(echo):
        break
    fired = gate.feed(echo[pos:pos + size]) or fired
    pos += size
check("홀수 길이로 쪼개 들어온 잔향에 열리지 않는다", not fired, gate.peak)
gate2 = SpeechGate(rms=0.01, frames=2)
loud = tone(0.09 * 1.41, 8000)
f2 = False
pos = 0
while pos < len(loud) and not f2:
    f2 = gate2.feed(loud[pos:pos + 777])
    pos += 777
check("실제 발화 크기는 조각 길이와 무관하게 열린다", f2)

print("=== 토큰 ===")
check("토큰은 bytes 로 비교한다(비ASCII 헤더에 500 대신 401)",
      'got[7:].strip().encode("utf-8", "surrogateescape")' in gw)
check("비ASCII 토큰이면 입구를 열지 않는다", "token.isascii()" in gw)
check("음성 업로드는 인증 뒤에 본문을 연다",
      gw.index("async def call_audio") < gw.index("form = await request.form()")
      and "UploadFile" not in gw)
check("막는 일(인식·SQLite)은 스레드로", "await run_in_threadpool(engine.transcribe" in gw)

# ═══ 예약 ═══════════════════════════════════════════════════════════════════
print("=== 예약 ===")
import main.features.scheduler as S
from pathlib import Path

clock = {"now": datetime(2026, 10, 27, 7, 0)}
ran_tasks = []
sp = Path(tempfile.mkdtemp()) / "scheduled_tasks.json"
sch = S.TaskScheduler(sp, lambda t: (ran_tasks.append(t["title"]) or "ok", False),
                      now=lambda: clock["now"])
sch.add("브리핑", "아침 브리핑", S.normalize_schedule("daily", "08:00"))
clock["now"] = datetime(2026, 10, 27, 21, 0)     # 켜 둔 채 07~21시 절전했다 깼다(스레드 없이 tick 만)
sch.tick()
check("절전에서 깬 뒤 13시간 늦은 아침 브리핑은 건너뛴다", ran_tasks == [], ran_tasks)
check("다음 실행은 내일 08:00", sch.list()[0]["next_run"] == "2026-10-28 08:00", sch.list()[0]["next_run"])
clock["now"] = datetime(2026, 10, 28, 9, 0)      # 1시간 늦음 — 유예 안
sch.tick()
check("유예 안의 지연은 그대로 한 번 돈다", ran_tasks == ["브리핑"], ran_tasks)

# ═══ BDI ════════════════════════════════════════════════════════════════════
print("=== BDI 도구 중단 ===")
from main.llm.llm_client import LLMClient, tool_stop_when


class _L(LLMClient):
    def initialize(self):
        return True


lc = _L(api_key="x", model="m")
ran = []
lc.register_function("probe", "p", {"type": "object", "properties": {}},
                     func=lambda: ran.append(1) or "ok")
st = {}
r_ok = lc._execute_function("probe", {}, status=st)
stop = {"why": None}
with tool_stop_when(lambda: stop["why"]):
    r_go = lc._execute_function("probe", {})
    stop["why"] = "취소됨"
    st2 = {}
    r_stop = lc._execute_function("probe", {}, status=st2)
check("멈춤 조건이 없으면 그대로 실행", r_ok == "ok" and r_go == "ok")
check("취소되면 다음 도구를 실행하지 않는다", len(ran) == 2 and st2.get("reason") == "stopped", r_stop)
r_after = lc._execute_function("probe", {})
check("블록을 벗어나면 조건이 풀린다", r_after == "ok")

from main.bdi.agent import AgentContext


class _Store:
    def __init__(self):
        self.rows = []

    def add_memory(self, *a, **k):
        self.rows.append(a)


stp = _Store()
flag = {"stop": False}
ctx = AgentContext("i1", "c1", stp, None, should_stop=lambda: flag["stop"])
ctx.remember("breadcrumb", "a")
flag["stop"] = True
ctx.remember("breadcrumb", "b")
check("닫힌 의도에는 기억을 쓰지 않는다", len(stp.rows) == 1)

# ═══ 3차 — 경미한 것 ═════════════════════════════════════════════════════════
print("=== 길찾기 시각 ===")
from main.app import _parse_clock

for txt, hm in (("15시 30분", (15, 30)), ("오후 3시", (15, 0)), ("오후 3시 30분", (15, 30)),
                ("15시 반", (15, 30)), ("15:30", (15, 30)), ("오전 12시", (0, 0))):
    d = _parse_clock(txt)
    check("'%s' → %02d:%02d" % (txt, hm[0], hm[1]), d is not None and (d.hour, d.minute) == hm, d)
check("못 알아들으면 None(조용히 '지금 출발'로 바꾸지 않는다)", _parse_clock("아무때나") is None)
check("내일", (_parse_clock("내일 9시").date() - datetime.now().date()).days == 1)

print("=== 점검 서명 ===")
import main.features.service_check as sc

x1 = {"items": [{"key": "scheduler", "state": "warn", "detail": "예약 2개 중 1개 실패 — '감시'\n실패: 10:01 시간 초과"}]}
x2 = {"items": [{"key": "scheduler", "state": "warn", "detail": "예약 2개 중 1개 실패 — '감시'\n실패: 11:47 페이지 없음"}]}
check("둘째 줄(매번 바뀌는 결과 글)이 달라도 같은 문제", sc.problem_signature(x1) == sc.problem_signature(x2))

print("=== 일정 알림·인사 플래그 ===")
from main.conversation.event_based_trigger import EventBasedTrigger

et = EventBasedTrigger({"proactive": {"enabled": True, "events": {"calendar_alerts": False,
                                                                  "time_based_greetings": True}}})
check("일정 알림만 꺼도 인사 트리거는 돈다", et.enabled is True, et.enabled)

print("=== 보관소 미리보기 ===")
src_cst = read("main/conversation/conversation_state_tracker.py")
check("belief 사실은 dict 면 text 만", 'str(f.get("text") or "") if isinstance(f, dict)' in src_cst)

print("=== 최종 검수에서 나온 것 ===")
from main.bdi.runner import IntentionRunner, RunHandle

rn = IntentionRunner()
old_h = RunHandle(run_id="R-1", intention_id="I-1", conversation_id="c", gen=1)
new_h = RunHandle(run_id="R-2", intention_id="I-1", conversation_id="c", gen=2)
rn._runs["I-1"] = new_h                      # 재계획으로 같은 의도의 새 run 이 이미 올라와 있다
rn.forget("I-1", old_h)
check("끝난 run 의 정리가 같은 의도의 새 run 을 지우지 않는다(같은 작업 중복 실행 방지)", rn._runs.get("I-1") is new_h)
rn.forget("I-1", new_h)
check("자기 handle 이면 지운다", "I-1" not in rn._runs)

from main.bdi.sweeper import Sweeper


class _C1:
    def complete(self, *a, **k):
        return "1"


holder = {"c": _C1()}
sw = Sweeper(None, lambda: holder["c"])
first = sw.llm
holder["c"] = _C1()
check("Sweeper 는 설정 저장으로 바뀐 지금 클라이언트를 쓴다(멈춘 옛것을 붙잡지 않는다)",
      sw.llm is holder["c"] and sw.llm is not first)

for txt in ("2026-10-28 오후 3시", "10월 28일 15시", "3:30 PM", "3시간 뒤", "월요일 9시"):
    check("'%s' 처럼 일부만 알아들을 시각은 None(조용히 틀린 시각을 내지 않는다)" % txt, _parse_clock(txt) is None)
check("밤 12시 = 자정", _parse_clock("밤 12시").hour == 0)

# ═══ WS 브리지 ══════════════════════════════════════════════════════════════
print("=== WS 브리지 ===")
import asyncio, queue, time
from main.gui.ws_gui import MivisWsGUI as WsGUI

g = WsGUI.__new__(WsGUI)
g._out_queue, g._out_lock = [], threading.Lock()
g._loop = g._conn = None
g._send_payload({"fn": "bootDone"})                    # 연결 전 — 버퍼로


class _WS:
    def __init__(self):
        self.sent = []

    async def send_text(self, t):
        self.sent.append(t)


ws = _WS()


async def _attach():
    g._loop = asyncio.get_running_loop()
    g._attach(ws)
    await asyncio.sleep(0.05)


asyncio.new_event_loop().run_until_complete(_attach())
check("연결 전에 보낸 것은 연결되자마자 나간다", ws.sent == ['{"fn": "bootDone"}'], ws.sent)
check("버퍼가 비었다", g._out_queue == [])

calls = []


class _Api:
    def usage_note(self, *a):
        time.sleep(0.3)
        calls.append("usage")

    def set_active_conversation(self, cid):
        calls.append(cid)


g._jsapi = _Api()
g._inbound_q, g._inbound_worker = queue.Queue(), None
t0 = time.time()
g._dispatch("usage_note", ["x"])
g._dispatch("set_active_conversation", ["c2"])
took = time.time() - t0
check("느린 fire-and-forget 이 수신 루프를 막지 않는다", took < 0.1, "%.3fs" % took)
for _ in range(50):
    if len(calls) == 2:
        break
    time.sleep(0.02)
check("순서는 지킨다(한 줄 스레드)", calls == ["usage", "c2"], calls)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
