# -*- coding: utf-8 -*-
"""예약·반복 작업 — scheduler.py(언제) + app 연결(무엇을·어떻게 알릴지).

지키는 것:
  · 일정 계산이 맞다(매일·요일·간격·한 번), 너무 잦은 간격(15분 미만)은 거부
  · 때가 되면 **하나씩** 돌고, 사용자가 대화 중이면 1분 미룬다(AI 브라우저를 같이 쓴다)
  · 한 번짜리는 끝나면 지운다 · 저장했다가 다시 읽힌다 · 앱이 꺼져 놓친 실행은 유예 안이면 곧 돈다
  · 조건 알림은 Claude 가 'NOTIFY: no' 면 **말을 걸지 않는다**(값은 기록), '항상' 작업은 알린다
  · 실행 중엔 AI 브라우저가 화면을 빼앗지 않는다(_turn_local.background) · 승인 필요한 일은 거부(백그라운드)
  · 예약 자체는 화면 승인을 받아야 생긴다
가짜 시계로 돈다(실제로 기다리지 않는다).
"""
import logging
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, ".")
from main.features import scheduler as S

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def err(fn):
    try:
        fn()
        return None
    except ValueError as e:
        return str(e)


print("=== 일정 계산 ===")
T = datetime(2026, 10, 27, 9, 30)          # 화요일 09:30
check("요일 파싱: '월,수,금'·'평일'·'주말'", S.parse_days("월,수,금") == [0, 2, 4] and S.parse_days("평일") == [0, 1, 2, 3, 4]
      and S.parse_days("주말") == [5, 6])
d = S.normalize_schedule("daily", "08:00")
check("매일 08:00 — 오늘은 지났으니 내일", S.next_run(d, T) == datetime(2026, 10, 28, 8, 0), S.next_run(d, T))
check("매일 10:00 — 오늘", S.next_run(S.normalize_schedule("daily", "10:00"), T) == datetime(2026, 10, 27, 10, 0))
w = S.normalize_schedule("weekly", "08:00", "금")
check("매주 금 08:00 — 이번 주 금요일", S.next_run(w, T) == datetime(2026, 10, 30, 8, 0), S.next_run(w, T))
check("간격 30분", S.next_run(S.normalize_schedule("interval", interval_minutes=30), T) == T + timedelta(minutes=30))
check("15분 미만 간격은 거부(구독 한도 보호)", "최소 15분" in (err(lambda: S.normalize_schedule("interval", interval_minutes=5)) or ""))
check("한 번 — 지난 시각이면 None", S.next_run({"kind": "once", "at": "2026-10-27 09:00"}, T) is None)
check("시각 형식이 틀리면 사람 말 오류", "HH:MM" in (err(lambda: S.normalize_schedule("daily", "8시")) or ""))
check("설명", S.describe(w) == "매주 금 08:00" and S.describe(d) == "매일 08:00")

print("=== 스케줄러 ===")
clock = {"now": T}
ran, busy = [], {"v": False}


def run_fn(task):
    ran.append(task["id"])
    return ("결과:%s" % task["title"], task["title"] == "알림")


path = Path(tempfile.mkdtemp()) / "scheduled_tasks.json"
sch = S.TaskScheduler(path, run_fn, is_busy=lambda: busy["v"], now=lambda: clock["now"])
a = sch.add("브리핑", "날씨 알려줘", S.normalize_schedule("daily", "10:00"), "always", "cid-1")
b = sch.add("알림", "가격 보고", S.normalize_schedule("interval", interval_minutes=60), "when_condition")
o = sch.add("한 번", "회의 알림", S.normalize_schedule("once", at="2026-10-27 09:45"))
check("추가하면 다음 실행이 정해진다", a["next_run"] == "2026-10-27 10:00" and o["next_run"] == "2026-10-27 09:45")
check("지난 한 번짜리는 거부", "지났습니다" in (err(lambda: sch.add("x", "y", {"kind": "once", "at": "2026-10-27 09:00"})) or ""))
sch.tick()
check("아직 때가 아니면 돌지 않는다", ran == [])
clock["now"] = datetime(2026, 10, 27, 9, 46)
busy["v"] = True
sch.tick()
check("대화 중이면 돌지 않고 1분 미룬다", ran == [] and sch.get(o["id"])["next_run"] == "2026-10-27 09:47", sch.get(o["id"]))
busy["v"] = False
clock["now"] = datetime(2026, 10, 27, 9, 48)
sch.tick()
check("때가 되면 돈다 — 한 번짜리는 끝나면 지운다", ran == [o["id"]] and sch.get(o["id"]) is None)
clock["now"] = datetime(2026, 10, 27, 10, 31)
sch.tick()
check("한 바퀴에 **하나씩**", len(ran) == 2)
sch.tick()
check("다음 바퀴에 나머지", len(ran) == 3 and set(ran[1:]) == {a["id"], b["id"]}, ran)
ta, tb = sch.get(a["id"]), sch.get(b["id"])
check("결과·횟수·다음 시각 기록", ta["last_result"] == "결과:브리핑" and ta["runs"] == 1 and ta["next_run"] == "2026-10-28 10:00", ta)
check("알렸는지 기록(조건 충족)", tb["last_notified"] == "2026-10-27 10:31")
sch.run_task(a["id"], manual=True)
check("지금 돌리기(수동)는 정해진 다음 시각을 바꾸지 않는다", sch.get(a["id"])["next_run"] == "2026-10-28 10:00")
sch2 = S.TaskScheduler(path, run_fn, now=lambda: clock["now"])
check("저장했다가 다시 읽힌다", {t["id"] for t in sch2.list()} == {a["id"], b["id"]})
check("지우기", sch2.cancel(b["id"]) and not sch2.cancel("nope") and len(sch2.list()) == 1)
clock["now"] = datetime(2026, 10, 30, 12, 0)          # 앱이 사흘 꺼져 있었다
sch3 = S.TaskScheduler(path, run_fn, now=lambda: clock["now"])
sch3._catch_up()
check("너무 오래 놓친 실행은 다음 정해진 때로 넘긴다", sch3.get(a["id"])["next_run"] == "2026-10-31 10:00", sch3.get(a["id"]))
check("상한 20개", S.MAX_TASKS == 20)

print("=== 앱 연결 ===")
from main.app import MivisApp


class Engine:
    def __init__(self):
        self.reqs = []

    def request_utterance(self, r):
        self.reqs.append(r)


class Llm:
    def __init__(self, reply):
        self.reply, self.calls, self.bg_seen = reply, [], None
        self.last_error = self.last_error_message = None

    def chat_stream(self, msg, **kw):
        self.calls.append((msg, kw))
        self.bg_seen = getattr(MivisApp._turn_local, "background", False)
        return self.reply


class A:
    _turn_local = MivisApp._turn_local
    _SCHEDULE_GROUPS = MivisApp._SCHEDULE_GROUPS
    _SCHEDULE_SYSTEM = MivisApp._SCHEDULE_SYSTEM
    _run_scheduled_task = MivisApp._run_scheduled_task
    _deliver_scheduled = MivisApp._deliver_scheduled
    logger = logging.getLogger("t")
    state_tracker = None
    gui = None
    _active_cid = "cid-active"

    def __init__(self, reply):
        self.llm_client, self.utterance_engine = Llm(reply), Engine()


app = A("쥐돌이 3종은 6,900원입니다(펫마켓).\nNOTIFY: yes")
summary, notified = app._run_scheduled_task({"id": "t1", "title": "가격 감시", "prompt": "7000원 아래면 알려", "notify": "when_condition"})
msg, kw = app.llm_client.calls[0]
check("백그라운드로 돈다(background=True, 작업 실행기 system, 허용 그룹)",
      kw.get("background") is True and "예약 작업 실행기" in kw.get("system_override", "") and "web_act" in kw.get("tool_groups", [])
      and "files_write" not in kw.get("tool_groups", []), kw.get("tool_groups"))
check("실행 중에는 AI 브라우저가 화면을 빼앗지 않는다(_turn_local.background)", app.llm_client.bg_seen is True)
check("끝나면 그 표시를 내린다", not getattr(MivisApp._turn_local, "background", False))
check("조건 충족(NOTIFY: yes) → 알린다, NOTIFY 줄은 메시지에서 뺀다", notified and "NOTIFY" not in summary and app.utterance_engine.reqs)
r = app.utterance_engine.reqs[0]
check("선제 발화 경로: event · 조건 알림은 high · 대화가 없으면 활성 탭",
      r.trigger_type == "event" and r.priority == "high" and r.context["conversation_id"] == "cid-active"
      and "가격 감시" in r.context["message"], (r.trigger_type, r.priority, r.context))

app = A("6,900원입니다. 조건(5000원 미만) 아님.\nNOTIFY: no")
summary, notified = app._run_scheduled_task({"id": "t2", "title": "가격 감시", "prompt": "5000원 아래면", "notify": "when_condition"})
check("조건 불충족(NOTIFY: no) → 말을 걸지 않는다, 확인한 값은 기록", not notified and not app.utterance_engine.reqs and "6,900" in summary)
app = A("오늘 날씨 맑음.\nNOTIFY: no")
summary, notified = app._run_scheduled_task({"id": "t3", "title": "브리핑", "prompt": "날씨", "notify": "always"})
check("'항상' 작업은 모델이 no 라 해도 알린다(priority normal)", notified and app.utterance_engine.reqs[0].priority == "normal")
app = A(None)
app.llm_client.last_error_message = "구독 한도"
summary, notified = app._run_scheduled_task({"id": "t4", "title": "x", "prompt": "y", "notify": "always"})
check("실패는 알리지 않고 사유를 기록", not notified and "구독 한도" in summary and not app.utterance_engine.reqs)

print("=== 도구 ===")
from main.llm.llm_client import LLMClient


class L(LLMClient):
    pass


class B:
    _turn_local = MivisApp._turn_local
    _active_cid = "c9"
    _register_schedule_tools = MivisApp._register_schedule_tools

    def __init__(self, answer):
        self.llm_client = L()
        self.task_scheduler = S.TaskScheduler(Path(tempfile.mkdtemp()) / "t.json", lambda t: ("ok", False))
        self.answer, self.asked = answer, []

    def request_approval(self, action, summary, preview=""):
        self.asked.append((action, summary, preview))
        return (True, "") if self.answer else (False, "사용자가 거부했습니다")


b = B(True)
b._register_schedule_tools()
f = b.llm_client.functions
check("도구 4개 · 예약은 승인 필요(백그라운드에서 예약을 만들 수 없다)",
      {"schedule_task", "list_scheduled_tasks", "cancel_scheduled_task", "run_scheduled_task_now"} <= set(f)
      and b.llm_client.requires_approval("schedule_task") and not b.llm_client.requires_approval("cancel_scheduled_task"))
out = f["schedule_task"]("아침 브리핑", "날씨와 일정", "daily", time="08:00")
check("승인되면 예약되고 다음 실행을 알려 준다", "예약했습니다" in out and len(b.task_scheduler.list()) == 1, out)
check("승인 카드에 일정·할 일·백그라운드 안내", "매일 08:00" in b.asked[0][1] and "백그라운드" in b.asked[0][2])
tid = b.task_scheduler.list()[0]["id"]
check("목록", tid in f["list_scheduled_tasks"]())
st = {}
res = b.llm_client._execute_function("schedule_task", {"title": "x", "prompt": "y", "schedule_type": "interval",
                                                      "interval_minutes": 5}, status=st)
check("잘못된 일정은 사람 말로 실패(5분)", "최소 15분" in res and st.get("ok") is False, res)
b2 = B(False)
b2._register_schedule_tools()
res = b2.llm_client._execute_function("schedule_task", {"title": "x", "prompt": "y", "schedule_type": "daily",
                                                       "time": "08:00"}, status=st)
check("거부되면 예약되지 않는다", not b2.task_scheduler.list() and "거부" in res)
check("지우기", "지웠습니다" in f["cancel_scheduled_task"](tid) and not b.task_scheduler.list())

print("=== 화면을 빼앗지 않는다 ===")
from main.llm import agent_tools as at


class G:
    def __init__(self):
        self.sent = []

    def _send(self, fn, *args):
        self.sent.append((fn,) + args)


class C:
    _turn_local = MivisApp._turn_local
    config = {"agent_fs": {}}

    def __init__(self):
        self.gui = G()


c = C()
llm = L()
at.register_agent_tools(llm, c)
llm.functions["open_web_page"]("https://example.com")
MivisApp._turn_local.background = True
try:
    llm.functions["navigate_web_page"]("https://example.com/b")
finally:
    MivisApp._turn_local.background = False
check("평소엔 탭을 앞으로 꺼낸다(background 없음, 프로필만)",
      c.gui.sent[0] == ("openAgentWebPage", "https://example.com", {"profile": "login"}), c.gui.sent[0])
check("예약 실행 중엔 {background: true} — 화면을 빼앗지 않는다",
      c.gui.sent[1] == ("navigateAgentWebPage", "https://example.com/b", {"profile": "login", "background": True}),
      c.gui.sent[1])
css = open("main/static/css/style.css", encoding="utf-8").read()
blk = css[css.index(".pane.agent-workspace:not(.active)"):]
blk = blk[:blk.index("}")]
check("AI 브라우저 탭은 안 보일 때 opacity:0 으로 깐다(display:none·visibility:hidden 이면 조작이 안 닿는다)",
      "opacity: 0" in blk and "display: flex" in blk and "visibility" not in blk, blk)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
