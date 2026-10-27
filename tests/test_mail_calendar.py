# -*- coding: utf-8 -*-
"""메일·일정 고리 — 못 읽은 것을 '없다'고 말하지 않는다.

  · 예약 작업이 로그인 화면에 막히면 조건 알림이어도 알린다('AI 탭에서 다시 로그인').
    (실구독 실측: 로그인된 메일함은 뒤에서 읽어 알렸고, 로그인을 지운 뒤에는 '다시 로그인해 주세요'를
     알렸다 — 둘 다 사용자의 대화 탭을 빼앗지 않았다.)
  · get_upcoming_events 도 다른 일정 도구처럼 '못 읽는 중' 관문을 지난다.
  · calendar_client.get_events 실패도 사유를 남긴다(빈 목록 = 일정 없음으로 오해하지 않게).
"""
import logging
import sys

sys.path.insert(0, ".")

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:240]) if extra else ""))
    if not cond:
        ok = False


from main.app import MivisApp  # noqa: E402

sysmsg = MivisApp._SCHEDULE_SYSTEM
check("예약 실행기: 로그인에 막히면 조건과 상관없이 NOTIFY: yes + 'AI 탭에서 다시 로그인'",
      "로그인 화면이 나와 못 했으면" in sysmsg and "조건과 상관없이 'NOTIFY: yes'" in sysmsg and "AI 탭에서 다시 로그인" in sysmsg)
check("규칙 번호가 맞고 마지막 줄 규칙이 남아 있다(%s 자리 하나)", sysmsg.count("%s") == 1 and "6) **맨 마지막 줄**" in sysmsg)

print("=== get_upcoming_events 관문 ===")
from main.llm.llm_client import LLMClient  # noqa: E402


class L(LLMClient):
    pass


class Svc:
    last_error = "Google 로그인이 만료되었거나 취소되었습니다(invalid_grant)"

    def get_upcoming_events(self, n):
        return []

    def format_events_for_llm(self, events):
        return "예정된 일정이 없습니다."


class A:
    _register_calendar_functions = MivisApp._register_calendar_functions
    _calendar_block_reason = MivisApp._calendar_block_reason
    logger = logging.getLogger("t")

    def __init__(self):
        self.llm_client = L()
        self.calendar_service = Svc()
        self.config = {}


a = A()
a._register_calendar_functions()
out = a.llm_client.functions["get_upcoming_events"]("3")
check("못 읽는 중이면 '일정 없음' 대신 사유", out.startswith("캘린더를 조회할 수 없습니다") and "invalid_grant" in out, out)
Svc.last_error = None
out = a.llm_client.functions["get_upcoming_events"]("3")
check("정상이면 그대로 조회", out == "예정된 일정이 없습니다.", out)

print("=== calendar_client.get_events 실패 사유 ===")
from main.integrations.calendar_client import GoogleCalendarClient  # noqa: E402


class Boom:
    def events(self):
        return self

    def list(self, **kw):
        return self

    def execute(self):
        raise Exception("<HttpError 403 ... accessNotConfigured>")


c = GoogleCalendarClient.__new__(GoogleCalendarClient)
c.service, c.last_error = Boom(), None
from datetime import datetime, timedelta  # noqa: E402
res = c.get_events(datetime.now(), datetime.now() + timedelta(days=1))
check("실패하면 빈 목록 + 사유(last_error)", res == [] and c.last_error, c.last_error)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
