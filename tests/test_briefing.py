# -*- coding: utf-8 -*-
"""아침 브리핑(briefing.py) — 날씨·오늘 일정·할 일을 정한 시각에 말로.

지키는 것:
  · 모으기는 코드가 한다 — 출처 하나가 죽어도 나머지는 말한다. 없는 것은 '못 봤다'.
  · AI 가 실패하거나 없으면 틀로 말한다(브리핑이 빠지는 날이 없다).
  · 설정이 정본: 켜기·시각·요일을 바꾸면 예약 작업 하나가 따라간다. 대화로 지워도 설정이 꺼진다.
  · 브리핑을 한 날은 오전 인사('좋은 아침입니다')를 또 하지 않는다.
  · 덤: 기본 좌표 0,0 을 진짜 좌표로 써서 적도 앞바다 날씨를 말하던 버그.
"""
import json
import logging
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.features import briefing as bf

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:300]) if extra else ""))
    if not cond:
        ok = False


NOW = datetime(2026, 10, 27, 7, 30)
W = {"ok": True, "place": "안양", "temp": 9.6, "feels": 7.2, "condition": "맑음", "tmin": 4.2, "tmax": 16.4,
     "day_condition": "비", "rain_prob": 70, "pm10_grade": "나쁨", "pm25_grade": "보통"}
CAL = {"ok": True, "connected": True, "today": [
    {"title": "치과", "start": "2026-10-27T14:30:00+09:00", "all_day": False, "location": "역 앞"},
    {"title": "엄마 생신", "start": "2026-10-27", "all_day": True, "location": ""},
    {"title": "팀 회의", "start": "2026-10-27T09:00:00+09:00", "all_day": False, "location": ""}]}
TASKS = {"ok": True, "connected": True, "items": [
    {"title": "보고서", "done": False, "due": "2026-10-30T00:00:00.000Z"},
    {"title": "택배 반품", "done": False, "due": "2026-10-27T00:00:00.000Z"},
    {"title": "끝난 일", "done": True, "due": None},
    {"title": "세금 납부", "done": False, "due": "2026-10-20T00:00:00.000Z"},
    {"title": "책 읽기", "done": False, "due": None}]}


class App:
    def __init__(self, w=W, cal=CAL, tasks=TASKS, llm=None):
        self._w, self._c, self._t, self.llm_client = w, cal, tasks, llm

    def _weather(self):
        if isinstance(self._w, Exception):
            raise self._w
        return self._w

    def _calendar_today(self):
        if isinstance(self._c, Exception):
            raise self._c
        return self._c

    def _tasks_list(self, force=False):
        return self._t


print("=== 모으기 ===")
f = bf.gather(App(), NOW)
check("날짜·요일", f["date"] == "10월 27일 화요일", f["date"])
check("일정: 종일 먼저, 그다음 시간순", [e["title"] for e in f["calendar"]["events"]] == ["엄마 생신", "팀 회의", "치과"],
      f["calendar"])
check("할 일: 끝난 것 빼고, 마감 지남 → 오늘 → 나머지",
      [(i["title"], i["due"]) for i in f["tasks"]["items"]] ==
      [("세금 납부", "지남"), ("택배 반품", "오늘"), ("보고서", "2026-10-30"), ("책 읽기", "")], f["tasks"])
f2 = bf.gather(App(w=RuntimeError("down"), cal={"ok": True, "connected": False, "reason": "캘린더가 연결되지 않았습니다"},
                   tasks={"ok": True, "connected": False, "reason": "Google 계정이 연결되지 않았습니다"}), NOW)
check("출처가 죽거나 끊겨도 터지지 않는다 — 각각 사유", not f2["weather"]["ok"] and "RuntimeError" in f2["weather"]["reason"]
      and not f2["calendar"]["ok"] and not f2["tasks"]["ok"], f2)

print("=== AI 에게 줄 사실 ===")
t = bf.facts_text(f)
check("날씨 한 줄에 우산 판단 재료(강수확률)·미세먼지", "강수확률 70%" in t and "미세먼지 나쁨" in t, t)
check("시각은 말로 읽히게(오전 9시)", "오전 9시 팀 회의" in t and "오후 2시 반 치과 @역 앞" in t, t)
check("할 일 마감 표시", "세금 납부 (마감 지남)" in t and "택배 반품 (마감 오늘)" in t, t)
t2 = bf.facts_text(f2)
check("못 본 것은 '못 봤음(사유)'", "날씨: 못 봤음" in t2 and "오늘 일정: 못 봤음(캘린더가" in t2 and "할 일: 못 봤음" in t2, t2)
check("say_time", bf.say_time("09:00") == "오전 9시" and bf.say_time("14:30") == "오후 2시 반"
      and bf.say_time("00:05") == "오전 12시 5분" and bf.say_time("12:00") == "오후 12시")

print("=== 틀(AI 없을 때) ===")
fb = bf.fallback_text(f)
check("우산·미세먼지를 챙긴다", "우산" in fb and "미세먼지" in fb, fb)
check("첫 일정을 말한다(종일 일정)", "첫 일정은 종일 엄마 생신" in fb, fb)
check("오늘까지 할 일", "오늘까지 할 일은 세금 납부 외 1개" in fb, fb)
check("음성용 — 목록 기호·마크다운 없음", not any(c in fb for c in ("•", "- ", "**", "#")), fb)
fb2 = bf.fallback_text(f2)
check("구글이 끊기면 일정·할 일을 한 문장으로", "일정과 할 일은 못 봤어요" in fb2 and "날씨는 못 봤어요" in fb2, fb2)

print("=== compose ===")


class LLM:
    def __init__(self, out=None, exc=None):
        self.out, self.exc, self.calls = out, exc, []
        self.system_prompt = "너는 MIVIS 다."

    def complete(self, system, user, **kw):
        self.calls.append((system, user, kw))
        if self.exc:
            raise self.exc
        return self.out


llm = LLM("좋은 아침이에요. 오늘은 비가 와요.")
r = bf.compose(App(llm=llm), NOW)
check("AI 가 말투를 입힌다(by=llm)", r["by"] == "llm" and r["text"].startswith("좋은 아침"), r)
sysmsg, user, kw = llm.calls[0]
check("system = 캐릭터 프롬프트 + 브리핑 규칙(지어내지 말 것·음성용)", sysmsg.startswith("너는 MIVIS 다.")
      and "절대 만들지 않는다" in sysmsg and "마크다운" in sysmsg, sysmsg[-200:])
check("AI 에겐 모은 사실만 준다", user == bf.facts_text(bf.gather(App(llm=llm), NOW)))
r = bf.compose(App(llm=LLM(exc=RuntimeError("세션 실패"))), NOW)
check("AI 가 터지면 틀로 말한다", r["by"] == "fallback" and r["text"].startswith("좋은 아침이에요"), r)
r = bf.compose(App(llm=LLM(out="")), NOW)
check("AI 가 빈 답이면 틀로 말한다", r["by"] == "fallback" and r["text"], r)
r = bf.compose(App(llm=None), NOW)
check("AI 가 아예 없어도 말한다", r["by"] == "fallback" and "10월 27일" in r["text"], r)

print("=== 앱: 설정 ↔ 예약 작업 ===")
from main.app import MivisApp
import main.app as appmod
from main.features.scheduler import TaskScheduler


class A:
    _sync_briefing_task = MivisApp._sync_briefing_task
    _briefing_schedule = MivisApp._briefing_schedule
    _run_briefing = MivisApp._run_briefing
    _run_scheduled_task = MivisApp._run_scheduled_task
    _deliver_scheduled = MivisApp._deliver_scheduled
    _register_schedule_tools = MivisApp._register_schedule_tools
    _register_daily_tools = MivisApp._register_daily_tools
    BRIEFING_TITLE = MivisApp.BRIEFING_TITLE
    _turn_local = threading.local()
    logger = logging.getLogger("t")

    def __init__(self, cfg):
        self.config = {"briefing": cfg}
        self.task_scheduler = TaskScheduler(Path(tempfile.mkdtemp()) / "s.json", run_fn=lambda t: None)
        self.delivered = []
        self.written = 0
        self.llm_client = None
        self.event_trigger = type("T", (), {"briefed_on": None})()
        self.utterance_engine = type("E", (), {"request_utterance": lambda s, r: a.delivered.append(r)})()
        self.state_tracker = None
        self._active_cid = "c1"
        self.gui = None

    def _write_config(self):
        self.written += 1

    def _weather(self):
        return W

    def _calendar_today(self):
        return CAL

    def _tasks_list(self, force=False):
        return TASKS


a = A({"enabled": True, "time": "07:30", "days": "매일"})
a._sync_briefing_task()
mine = [t for t in a.task_scheduler.list() if t.get("builtin") == "briefing"]
check("켜져 있으면 예약 작업 하나를 만든다(builtin=briefing)", len(mine) == 1 and mine[0]["title"] == "아침 브리핑"
      and mine[0]["schedule"] == {"kind": "daily", "time": "07:30", "days": list(range(7))}, mine)
a._sync_briefing_task()
check("다시 맞춰도 하나뿐", len([t for t in a.task_scheduler.list() if t.get("builtin")]) == 1)
a.config["briefing"].update(time="06:45", days="평일")
a._sync_briefing_task()
mine = [t for t in a.task_scheduler.list() if t.get("builtin") == "briefing"]
check("시각·요일을 바꾸면 그 작업을 옮긴다(평일=월~금)", len(mine) == 1 and mine[0]["schedule"]["time"] == "06:45"
      and mine[0]["schedule"]["days"] == [0, 1, 2, 3, 4] and mine[0]["next_run"].endswith("06:45"), mine)
a.config["briefing"]["time"] = "25:99"
a._sync_briefing_task()
check("이상한 시각이면 건드리지 않는다(죽지 않음)", [t for t in a.task_scheduler.list() if t.get("builtin")][0]["schedule"]["time"] == "06:45")
a.config["briefing"].update(time="06:45", enabled=False)
a._sync_briefing_task()
check("끄면 지운다", not [t for t in a.task_scheduler.list() if t.get("builtin")])

print("=== 앱: 실행 ===")
a.config["briefing"]["enabled"] = True
a._sync_briefing_task()
task = [t for t in a.task_scheduler.list() if t.get("builtin")][0]
text, notified = a._run_scheduled_task(task)
req = a.delivered[-1]
check("LLM 이 없어도 브리핑한다(틀) — 예약 실행기가 LLM 검사보다 먼저 본다", notified and text.startswith("좋은 아침이에요"), text)
check("머리말 없이 그대로 말한다('…확인했어요' 아님)", req.context["message"] == text, req.context)
check("high — 정한 시각의 알람이라 '조용히' 모드에서도", req.priority == "high")
check("브리핑한 날을 트리거에 알린다(오전 인사 생략용)", a.event_trigger.briefed_on == datetime.now().strftime("%Y-%m-%d"))


from main.llm.llm_client import LLMClient, ToolFailure


class L(LLMClient):
    pass


a.llm_client = L()
a._register_schedule_tools()
a._register_daily_tools()
names = {n: a.llm_client.function_meta[n]["group"] for n in ("get_weather", "get_tasks", "morning_briefing", "set_morning_briefing")}
check("대화 도구 4개(daily 그룹)", set(names.values()) == {"daily"}, names)
check("날씨 도구: 한 줄", "강수확률 70%" in a.llm_client.functions["get_weather"](), a.llm_client.functions["get_weather"]())
check("할 일 도구: 안 끝난 것만", "끝난 일" not in a.llm_client.functions["get_tasks"]()
      and "세금 납부" in a.llm_client.functions["get_tasks"]())
r = a.llm_client.functions["set_morning_briefing"](True, "07:00", "주말")
mine = [t for t in a.task_scheduler.list() if t.get("builtin")]
check("대화로 바꾸면 설정 저장 + 작업이 따라간다", a.config["briefing"]["time"] == "07:00" and a.written >= 1
      and mine[0]["schedule"]["days"] == [5, 6], (r, mine))
try:
    a.llm_client.functions["set_morning_briefing"](True, "아침", "")
    bad = False
except ToolFailure:
    bad = True
check("이상한 시각은 거부하고 설정을 되돌린다", bad and a.config["briefing"]["time"] == "07:00", a.config["briefing"])
before = a.written
r = a.llm_client.functions["cancel_scheduled_task"](mine[0]["id"])
check("예약 목록에서 브리핑을 지우면 설정도 꺼진다(다음 기동이 되살리지 않게)",
      a.config["briefing"]["enabled"] is False and a.written == before + 1 and not a.task_scheduler.list(), r)
check("예약 작업 그룹에 daily(날씨·할 일)", "daily" in MivisApp._SCHEDULE_GROUPS)

print("=== 오전 인사 생략 ===")
import main.conversation.event_based_trigger as ebt


class FixedDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 27, 9, 1)


ebt.datetime = FixedDT
try:
    sent = []
    trig = ebt.EventBasedTrigger(config={"proactive": {"events": {"greeting_times": ["09:00", "18:00"],
                                                                  "greeting_session_only": False}}},
                                 decision_engine=type("D", (), {"request_utterance": lambda s, r: sent.append(r)})())
    trig.briefed_on = "2026-10-27"
    trig.check_time_based_greeting()
    check("브리핑한 날 09:00 인사는 하지 않는다", not sent, sent)
    trig2 = ebt.EventBasedTrigger(config={"proactive": {"events": {"greeting_times": ["09:00"],
                                                                   "greeting_session_only": False}}},
                                  decision_engine=type("D", (), {"request_utterance": lambda s, r: sent.append(r)})())
    trig2.check_time_based_greeting()
    check("브리핑 안 한 날은 그대로 인사한다", len(sent) == 1 and sent[0].context["message"] == "좋은 아침입니다.", sent)
finally:
    ebt.datetime = datetime

print("=== 덤: 기본 좌표 0,0 ===")


class WA:
    _weather = MivisApp._weather
    logger = logging.getLogger("t")
    location_service = None
    config = {"location": {"default_lat": 0, "default_lng": 0}}


w = WA()._weather()
check("0,0 은 '안 정함' — 적도 앞바다 날씨를 말하지 않는다", not w.get("ok") and "위치" in w.get("reason", ""), w)

print("=== 배선 ===")
read = lambda p: open(p, encoding="utf-8").read()
src, st_js = app_source(), read("main/static/js/tabs/settings_tab.js")
check("기본 설정: 켜짐·08:00·매일", '"briefing": {' in src and '"time": "08:00"' in src)
check("기동·설정 저장 때 맞춘다", src.count("self._sync_briefing_task()") >= 2)
check("브리지 4곳 + 넉넉한 시간", 'register_callback("briefing_now"' in src and "def briefing_now(self)" in read("main/gui/webview_gui.py")
      and '"briefing_now",' in read("main/gui/ws_gui.py") and "briefing_now: 120000" in read("electron_poc/preload.js"))
check("설정 화면: 켜기·시각·요일·지금 들어 보기", all(x in read("main/static/index.html") for x in
      ('id="set-brief-enabled"', 'id="set-brief-time"', 'id="set-brief-days"', 'id="set-brief-now"')))
check("fill·collect 짝", "fillBriefing(_fullConfig)" in st_js and "next.briefing.enabled = _checked('set-brief-enabled')" in st_js)
check("날씨: 강수확률·하루 날씨를 받는다", "precipitation_probability_max" in read("main/integrations/weather_client.py"))

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
