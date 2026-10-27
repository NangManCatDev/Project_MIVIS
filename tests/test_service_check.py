# -*- coding: utf-8 -*-
"""시작 점검(service_check) — 바깥 서비스가 지금 되는가를 켤 때 말한다.

지키는 것:
  · 항목마다 판정이 맞다(ok/warn/err/off) — 꺼 둔 기능은 문제로 세지 않는다.
  · 한 항목이 느리거나 죽어도 나머지는 끝나고, 전체가 시간 안에 끝난다.
  · 비밀 값(키)은 결과에 없다.
  · 같은 문제는 한 번만 알린다(켤 때마다 잔소리하지 않는다). 바뀌면 다시 알린다.
  · 덤으로 고친 것: claude_code 로 설정을 저장해도 LLM 이 꺼지지 않는다 / 구글 토큰 만료 사유가 남는다 /
    구글을 다시 연결하면 캘린더가 바로 붙고 일정 알림 트리거도 새 캘린더를 본다.
"""
import http.server
import json
import logging
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.features import service_check as sc

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:300]) if extra else ""))
    if not cond:
        ok = False


class App:
    def __init__(self, **kw):
        self.config = kw.pop("config", {})
        self.llm_client = None
        self.voice_synthesis = None
        self.voice_recognition = None
        self.calendar_service = None
        self.task_scheduler = None
        self.__dict__.update(kw)


print("=== 대화 AI ===")
cc = type("CC", (), {"account_status": lambda s: {"ok": True, "subscription": "max"}})()
r = sc.check_llm(App(config={"llm": {"provider": "claude_code"}}, llm_client=cc))
check("claude_code 로그인 확인 → ok(구독 종류)", r[0] == "ok" and "max" in r[1], r)
bad = type("CC", (), {"account_status": lambda s: {"ok": False, "auth": True, "error": "구독 로그인이 확인되지 않습니다"}})()
r = sc.check_llm(App(config={"llm": {"provider": "claude_code"}}, llm_client=bad))
check("구독 로그인 없음 → err + '/login' 안내", r[0] == "err" and "/login" in r[2], r)
r = sc.check_llm(App(config={"llm": {"provider": "openai"}}))
check("OpenAI 키 없음 → err", r[0] == "err" and "키" in r[1], r)

print("=== OpenAI 부가 기능(PDF·문서 검색) ===")
r = sc.check_openai_features(App(config={"llm": {"provider": "claude_code", "api_key": ""}}))
check("키 없음 → warn(대화는 되지만 PDF·의미 검색이 꺼짐)", r[0] == "warn" and "PDF" in r[1], r)
r = sc.check_openai_features(App(config={"llm": {"provider": "anthropic", "api_key": "sk-ant-xxx"}}))
check("Anthropic 키는 OpenAI 기능에 못 쓴다 → 키 없음으로 본다", r[0] == "warn", r)


class QuotaErr(Exception):
    code = "insufficient_quota"


_real_probe = sc._probe_openai
import openai  # noqa: E402


class _FakeEmb:
    def __init__(self, exc):
        self.exc = exc

    def create(self, **kw):
        if self.exc:
            raise self.exc
        return {"data": []}


class _FakeOpenAI:
    exc = None

    def __init__(self, **kw):
        self.embeddings = _FakeEmb(_FakeOpenAI.exc)


_orig_openai = openai.OpenAI
openai.OpenAI = _FakeOpenAI
try:
    _FakeOpenAI.exc = QuotaErr("Error code: 429 - insufficient_quota")
    r = sc.check_openai_features(App(config={"llm": {"provider": "claude_code", "api_key": "sk-SECRET-KEY-123"}}))
    check("크레딧 소진 → err + 충전 안내", r[0] == "err" and "크레딧" in r[1] and "Billing" in r[2], r)
    _FakeOpenAI.exc = type("AuthenticationError", (Exception,), {})("bad key")
    r = sc.check_openai_features(App(config={"llm": {"api_key": "sk-x"}}))
    check("키 거부 → err + 재발급 안내", r[0] == "err" and "거부" in r[1], r)
    _FakeOpenAI.exc = None
    r = sc.check_openai_features(App(config={"llm": {"api_key": "sk-x"}}))
    check("정상 → ok", r[0] == "ok", r)
finally:
    openai.OpenAI = _orig_openai

print("=== 구글 ===")


class G:
    def __init__(self, st, alive=True):
        self.st, self.alive = st, alive

    def status(self):
        return dict(self.st)

    def check_client(self, timeout=6):
        return {"alive": self.alive, "reason": "삭제된 클라이언트"}


def gapp(st, cal=None, svc=None, alive=True):
    g = G(st, alive)
    return App(config={"calendar": cal or {}}, _google=lambda: g, calendar_service=svc)


r = sc.check_google(gapp({"connected": True, "has_client": True}, {"enabled": True}, svc=object()))
check("연결됨 + 캘린더 붙음 → ok", r[0] == "ok", r)
r = sc.check_google(gapp({"connected": True, "has_client": True}, {"enabled": True}, svc=None))
check("로그인은 됐는데 캘린더가 안 붙음 → warn", r[0] == "warn", r)
r = sc.check_google(gapp({"connected": False, "has_client": True, "error": "Google 로그인이 만료되었거나 취소되었습니다(invalid_grant)"},
                         {"enabled": True}))
check("토큰 만료 → err + 사유 + 다시 연결 안내", r[0] == "err" and "invalid_grant" in r[1] and "Google 연결" in r[2], r)
r = sc.check_google(gapp({"connected": False, "has_client": False}, {}))
check("한 번도 안 씀 → off(문제 아님)", r[0] == "off", r)
r = sc.check_google(gapp({"connected": False, "has_client": True}, {"enabled": True}, alive=False))
check("OAuth 클라이언트가 지워짐 → err", r[0] == "err" and "삭제" in r[1], r)

print("=== TTS ===")
check("꺼 둠 → off", sc.check_tts(App(config={"tts": {"enabled": False}}))[0] == "off")
check("켰는데 초기화 안 됨 → err", sc.check_tts(App(config={"tts": {"enabled": True}}))[0] == "err")


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()


srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % srv.server_address[1]
vs = type("VS", (), {"_api_base": lambda s: base})()
r = sc.check_tts(App(config={"tts": {"enabled": True}}, voice_synthesis=vs))
check("서버 /health 200 → ok", r[0] == "ok", r)
srv.shutdown()
srv.server_close()
r = sc.check_tts(App(config={"tts": {"enabled": True}}, voice_synthesis=vs))
check("서버가 꺼짐 → err + '글로만 나온다'", r[0] == "err" and "글로만" in r[1], r)

print("=== 그 밖 ===")
check("음성 인식 꺼 둠 → off", sc.check_stt(App(config={"voice": {"enabled": False}}))[0] == "off")
check("카카오 꺼 둠 → off", sc.check_kakao(App(config={"kakao": {"enabled": False}}))[0] == "off")
check("카카오 켰는데 키 없음 → err", sc.check_kakao(App(config={"kakao": {"enabled": True}}))[0] == "err")
check("폰 꺼 둠 → off", sc.check_mobile(App(config={"mobile": {"enabled": False}}))[0] == "off")
r = sc.check_mobile(App(config={"mobile": {"enabled": True}}, _mobile_status=lambda: {"running": True}))
check("폰은 되는데 FCM 없음 → warn(푸시 꺼짐)", r[0] == "warn" and "푸시" in r[1], r)
r = sc.check_mobile(App(config={"mobile": {"enabled": True}}, _mobile_status=lambda: {"running": False, "reason": "포트 사용 중"}))
check("게이트웨이가 안 떴음 → err + 사유", r[0] == "err" and "포트" in r[1], r)
sch = type("S", (), {"list": lambda s: [{"title": "아침 브리핑", "last_result": "실패: 응답 없음"},
                                        {"title": "메일", "last_result": "새 메일 없음"}]})()
r = sc.check_scheduler(App(task_scheduler=sch))
check("최근 실패한 예약 → warn + 그 작업 이름", r[0] == "warn" and "아침 브리핑" in r[1], r)
r = sc.check_weather(App(_weather=lambda: {"ok": False, "reason": "위치를 알 수 없습니다"}))
check("날씨 실패 → warn + 사유", r[0] == "warn" and "위치" in r[1], r)

print("=== run_checks: 시간 제한·예외·캐시·비밀 ===")
saved = (list(sc.CHECKS), sc.CHECK_TIMEOUT)
sc.CHECKS[:] = [
    ("fast", "빠름", lambda a: ("ok", "됨", ""), ""),
    ("slow", "느림", lambda a: (time.sleep(5), ("ok", "", ""))[1], ""),
    ("boom", "터짐", lambda a: 1 / 0, ""),
    ("cfg", "키 보기", lambda a: ("err", "키 확인 필요", "설정"), "google_connect"),
]
sc.CHECK_TIMEOUT = 1.0
t0 = time.time()
res = sc.run_checks(App(config={"llm": {"api_key": "sk-SECRET-KEY-123"}}), use_cache=False)
dt = time.time() - t0
by = {i["key"]: i for i in res["items"]}
check("느린 항목이 있어도 시간 제한 안에 끝난다(%.1fs)" % dt, dt < 2.5, dt)
check("느린 항목 → warn '안에 확인하지 못했습니다'", by["slow"]["state"] == "warn" and "확인하지 못했" in by["slow"]["detail"])
check("터진 항목 → warn(나머지는 계속)", by["boom"]["state"] == "warn" and by["fast"]["state"] == "ok")
check("문제 수: warn·err 만 센다", res["problems"] == 3, res["problems"])
check("action 은 문제일 때만 화면에 준다", by["cfg"]["action"] == "google_connect" and by["fast"]["action"] == "")
check("결과에 키 값이 없다", "SECRET" not in json.dumps(res, ensure_ascii=False))
again = sc.run_checks(App(), use_cache=True)
check("1분 안의 재요청은 캐시", again is res)
sc.CHECKS[:], sc.CHECK_TIMEOUT = saved
txt = sc.summary_text(res)
check("요약 글은 문제만(✅ 없음)", "빠름" not in txt and "키 보기" in txt and "→ 설정" in txt, txt)
a = {"items": [{"key": "x", "state": "err", "detail": "d"}, {"key": "y", "state": "ok", "detail": "z"}]}
b = {"items": [{"key": "y", "state": "ok", "detail": "다름"}, {"key": "x", "state": "err", "detail": "d"}]}
c = {"items": [{"key": "x", "state": "err", "detail": "달라짐"}]}
check("같은 문제면 같은 서명(정상 항목이 바뀐 건 무시)", sc.problem_signature(a) == sc.problem_signature(b))
check("문제가 바뀌면 다른 서명", sc.problem_signature(a) != sc.problem_signature(c))

print("=== 앱: 켤 때 한 번만 알린다 ===")
from main.app import MivisApp
import main.app as appmod

tmp = Path(tempfile.mkdtemp())
_real_state_dir = appmod.state_paths.state_dir
appmod.state_paths.state_dir = lambda: tmp


class Gui:
    def __init__(self):
        self.msgs = []

    def add_mivis_message(self, m, conversation_id=None):
        self.msgs.append(m)


class A:
    _startup_service_check = MivisApp._startup_service_check
    _service_check = MivisApp._service_check
    SERVICE_CHECK_NOTICE = MivisApp.SERVICE_CHECK_NOTICE
    SERVICE_CHECK_DELAY = 0
    logger = logging.getLogger("t")

    def __init__(self):
        self.gui = Gui()
        self.voice_synthesis = None


state = {"detail": "크레딧 소진"}
saved = list(sc.CHECKS)
sc.CHECKS[:] = [("openai", "OpenAI", lambda a: ("err", state["detail"], "충전"), ""),
                ("llm", "대화 AI", lambda a: ("ok", "됨", ""), "")]
try:
    a = A()
    a._startup_service_check()
    check("처음: 문제를 대화창에 알린다", len(a.gui.msgs) == 1 and "크레딧 소진" in a.gui.msgs[0] and "→ 충전" in a.gui.msgs[0],
          a.gui.msgs)
    a._startup_service_check()
    check("다시 켰는데 같은 문제 → 또 말하지 않는다", len(a.gui.msgs) == 1, a.gui.msgs)
    state["detail"] = "키 거부"
    a._startup_service_check()
    check("문제가 바뀌면 다시 알린다", len(a.gui.msgs) == 2 and "키 거부" in a.gui.msgs[1], a.gui.msgs)
    sc.CHECKS[:] = [("llm", "대화 AI", lambda a: ("ok", "됨", ""), "")]
    a._startup_service_check()
    check("문제가 없어지면 조용하다(기록만 비운다)", len(a.gui.msgs) == 2)
    sc.CHECKS[:] = [("openai", "OpenAI", lambda a: ("err", "키 거부", "충전"), "")]
    a._startup_service_check()
    check("없어졌던 문제가 다시 생기면 다시 알린다", len(a.gui.msgs) == 3, a.gui.msgs)
    r = a._service_check()
    check("설정 화면용 _service_check: ok + items", r.get("ok") and r.get("items"), r)
finally:
    sc.CHECKS[:] = saved
    appmod.state_paths.state_dir = _real_state_dir

print("=== 덤으로 고친 것 ===")
src = app_source()
check("설정 저장: claude_code 는 키 없이도 LLM 을 다시 띄운다",
      'if api_key or llm_config.get("provider", "openai") == "claude_code":' in src)


class T:
    calendar_service = "옛 캘린더"


class R:
    _reattach_calendar = MivisApp._reattach_calendar
    llm_client = None

    def __init__(self):
        self.calendar_service = None
        self.event_trigger = T()

    def _initialize_calendar(self):
        self.calendar_service = "새 캘린더"


r = R()
r._reattach_calendar()
check("캘린더를 다시 붙이면 일정 알림 트리거도 새 캘린더를 본다", r.event_trigger.calendar_service == "새 캘린더")


class GA:
    def start_auth(self, on_done):
        on_done({"connected": True})
        return {"ok": True}


class C:
    _google_connect = MivisApp._google_connect
    logger = logging.getLogger("t")

    def __init__(self, cal):
        self.config = {"calendar": cal}
        self.reattached = 0
        self.written = 0
        self.gui = type("Gx", (), {"push_js": lambda s, *a: None})()

    def _google(self):
        return GA()

    def _reattach_calendar(self):
        self.reattached += 1

    def _write_config(self):
        self.written += 1


appmod.CALENDAR_AVAILABLE = True
c = C({"enabled": False})
c._google_connect()
check("구글 연결 완료 → 캘린더를 켜고 바로 붙인다(재시작 없이)", c.reattached == 1 and c.config["calendar"]["enabled"] is True
      and c.written == 1, (c.reattached, c.config))
c = C({"enabled": False, "enabled_by_user": True})
c._google_connect()
check("사용자가 캘린더를 직접 껐으면 존중한다", c.reattached == 0 and c.config["calendar"]["enabled"] is False)

from main.integrations.google_auth import GoogleAuth


class Creds:
    expired, refresh_token, valid = True, "r", False

    def refresh(self, req):
        raise Exception("('invalid_grant: Token has been expired or revoked.', {...})")


ga = GoogleAuth.__new__(GoogleAuth)
ga._lock, ga._creds, ga._last_error, ga._authorizing = threading.RLock(), None, "", False
ga._load = lambda: Creds()
ga._has_scopes = lambda creds: True
check("토큰 갱신 실패 → None", ga.credentials() is None)
check("…그리고 사유가 남는다(예전엔 비어 있었다)", "invalid_grant" in ga._last_error and "다시 연결" in ga._last_error, ga._last_error)

print("=== 배선 ===")
read = lambda f: open(f, encoding="utf-8").read()
check("브리지 4곳: app 콜백 · JsApi · ws_gui · preload",
      'register_callback("service_check"' in src and "def service_check(self)" in read("main/gui/webview_gui.py")
      and '"service_check",' in read("main/gui/ws_gui.py") and "'service_check'," in read("electron_poc/preload.js"))
check("preload: 점검은 15초로 끊지 않는다", "service_check: 60000" in read("electron_poc/preload.js"))
check("설정 화면: 상태 점검 칸·다시 점검·처음 펼칠 때 점검",
      'id="acc-check"' in read("main/static/index.html") and "runServiceCheck" in read("main/static/js/tabs/settings_tab.js")
      and "this.dataset.acc === 'acc-check' && !_checkLoaded" in read("main/static/js/tabs/settings_tab.js"))
check("기동이 끝나면 뒤에서 점검", "target=self._startup_service_check" in src)
check("AI 도구 check_services(읽기 전용, core)", 'name="check_services"' in src and 'group="core")' in src)
check("Claude 계정 확인은 모델을 부르지 않는다(도구 없는 세션 + 계정 정보만)",
      "def account_status" in read("main/llm/llm_claude_code.py") and "with_tools=False" in read("main/llm/llm_claude_code.py"))

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
