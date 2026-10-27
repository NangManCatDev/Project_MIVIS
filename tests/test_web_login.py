# -*- coding: utf-8 -*-
"""내 로그인으로 웹 작업(원칙 3-d) — AI 전용 로그인 프로필 · 로그인 부탁 · 넓어진 승인.

지키는 것:
  · 로그인은 사람이 한다 — browser_ask_login 은 AI 탭 위에 카드를 띄우고 기다릴 뿐이다.
    백그라운드(예약 작업)·통화 중이면 묻지 않고 실패한다(사람이 화면에 없다).
  · AI 브라우저 프로필은 사용자의 MIVIS 브라우저와 **별개** — persist:mivis-agent(로그인 유지)
    또는 mivis-agent(끄면 사라짐). 지우기도 그 둘만.
  · 로그인 상태에서 남에게 보이거나 계정을 바꾸는 버튼(답장·전달·보관·저장 …)은 승인.
    쿠키 배너의 동의·수락은 묻지 않는다.
(렌더러·Electron 쪽 실제 동작 — 로그인 유지, 지우기, 팝업 — 은 Electron 하네스로 따로 확인했다.)
"""
import json
import logging
import sys
import threading

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.llm import agent_tools as at
from main.llm.llm_client import LLMClient, ToolFailure

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


print("=== 넓어진 승인 판정 ===")
J = at._judge_web_action
B = lambda text, **kw: dict({"tag": "button", "type": "button", "text": text}, **kw)
for label in ("답장", "전달", "보관처리", "휴지통으로 이동", "스팸 신고", "차단하기", "팔로우", "좋아요", "댓글 등록",
              "설정 저장", "Reply", "Forward", "Archive", "Move to trash", "Report spam", "Follow", "Like", "Invite",
              "Comment", "Save changes"):
    check("'%s' → 승인" % label, J(B(label), "click")[0] == "ask", J(B(label), "click"))
for label in ("모두 동의", "Accept all", "수락", "Following", "Saved", "Unlike", "받은편지함", "더보기"):
    check("'%s' → 자유(쿠키 배너·상태 표시·탭)" % label, J(B(label), "click")[0] == "ok", J(B(label), "click"))
check("Gmail 식 div role=button '보내기' → 승인", J({"tag": "div", "role": "button", "text": "보내기 (Ctrl-Enter)"}, "click")[0] == "ask")
check("링크는 여전히 이동일 뿐 — '보낸편지함' 링크 자유",
      J({"tag": "a", "text": "보낸편지함", "href": "https://mail.example/sent"}, "click")[0] == "ok")

print("=== 프로필 ===")


class Cfg:
    def __init__(self, config):
        self.config = config


P = at.agent_web_profile
check("기본(설정 없음) → 로그인 유지", P(Cfg({})) == "login" and P(None) == "login")
check("keep_login=true → 로그인 유지", P(Cfg({"agent_web": {"keep_login": True}})) == "login")
check("keep_login=false → 격리(끄면 사라짐)", P(Cfg({"agent_web": {"keep_login": False}})) == "isolated")
check("이상한 값은 기본(로그인 유지)", P(Cfg({"agent_web": "x"})) == "login" and P(Cfg(None)) == "login")


class G:
    def __init__(self):
        self.sent, self.calls = [], []

    def _send(self, fn, *args):
        self.sent.append((fn,) + args)

    def request(self, fn, *args, timeout=12.0):
        self.calls.append((fn,) + args)
        return None


class L(LLMClient):
    pass


class App:
    def __init__(self, config=None, answer=True):
        self.config = config if config is not None else {"agent_fs": {}}
        self.gui, self.answer, self.asked = G(), answer, []

    def request_approval(self, action, summary, preview="", **card):
        self.asked.append((action, summary, preview, card))
        self.order = list(self.gui.sent)
        return (True, "") if self.answer else (False, "사용자가 거부했습니다")


app = App({"agent_fs": {}, "agent_web": {"keep_login": False}})
llm = L()
at.register_agent_tools(llm, app)
llm.functions["open_web_page"]("https://mail.example/")
check("페이지를 열 때 프로필을 렌더러에 알린다(격리)",
      app.gui.sent[-1] == ("openAgentWebPage", "https://mail.example/", {"profile": "isolated"}), app.gui.sent[-1])
app.config["agent_web"]["keep_login"] = True
llm.functions["navigate_web_page"]("https://mail.example/inbox")
check("설정을 바꾸면 재시작 없이 다음 열기부터(로그인 유지)",
      app.gui.sent[-1][2] == {"profile": "login"}, app.gui.sent[-1])

print("=== 로그인 부탁(browser_ask_login) ===")
app = App(answer=True)
llm = L()
names = at.register_agent_tools(llm, app)
check("등록된다(web_act 그룹)", "browser_ask_login" in names and llm.function_meta["browser_ask_login"]["group"] == "web_act")
check("도구 단위 승인 표시는 없다 — 카드는 도구가 직접 띄운다", not llm.requires_approval("browser_ask_login"))
r = llm.functions["browser_ask_login"]("테스트 메일", "받은 메일을 보려면", "https://mail.example/login")
act, summary, preview, card = app.asked[0]
check("로그인 카드: kind=login · 5분 · '로그인 완료/취소' 버튼",
      card.get("kind") == "login" and card.get("timeout") == at.LOGIN_WAIT_SEC == 300
      and card.get("labels", {}).get("yes") == "로그인 완료" and card.get("labels", {}).get("no") == "취소", card)
check("카드 문구: 사이트·직접 로그인·비밀번호는 AI 가 안 본다",
      "테스트 메일" in act and "직접 로그인" in summary and "비밀번호" in preview and "받은 메일을 보려면" in preview,
      (act, summary, preview))
check("url 을 주면 **묻기 전에** 그 로그인 페이지를 연다(프로필 포함)",
      app.order == [("openAgentWebPage", "https://mail.example/login", {"profile": "login"})], app.order)
check("완료하면 이어서 하라는 안내(snapshot)", "browser_snapshot" in r, r)

app = App({"agent_web": {"keep_login": False}}, answer=True)
llm = L()
at.register_agent_tools(llm, app)
llm.functions["browser_ask_login"]("학교 포털")
check("로그인 유지가 꺼져 있으면 카드에 그 사실을 알린다", "로그인 유지가 꺼져" in app.asked[0][2], app.asked[0][2])
check("url 이 없으면 아무 페이지도 열지 않는다", app.gui.sent == [], app.gui.sent)

app = App(answer=False)
llm = L()
at.register_agent_tools(llm, app)
st = {}
res = llm._execute_function("browser_ask_login", {"site": "테스트 메일"}, status=st)
check("취소하면 실패로 기록 + 사용자가 직접 로그인해 두라는 안내", st.get("ok") is False and "직접 로그인" in res
      and "거부" in res, res)

print("=== 진짜 request_approval — 카드 종류·버튼 글자, 백그라운드 거부 ===")
from main.app import MivisApp


class RG:
    def __init__(self):
        self.pushed, self.sent, self.reply = [], [], None

    def push_js(self, fn, payload):
        self.pushed.append((fn, payload))
        if fn == "approvalRequest" and self.reply is not None:
            threading.Timer(0.05, lambda: A._approval_reply(a, payload["id"], self.reply)).start()

    def _send(self, fn, *args):
        self.sent.append((fn,) + args)


class A:
    APPROVAL_TIMEOUT = MivisApp.APPROVAL_TIMEOUT
    request_approval = MivisApp.request_approval
    _approval_reply = MivisApp._approval_reply
    _push_js = MivisApp._push_js
    logger = logging.getLogger("t")

    def __init__(self):
        self._turn_local = threading.local()
        self._call_sinks = {}
        self._approvals = {}
        self._approvals_lock = threading.Lock()
        self.gui = RG()
        self.config = {}


a = A()
llm = L()
at.register_agent_tools(llm, a)
st = {}
res = llm._execute_function("browser_ask_login", {"site": "테스트 메일"}, status=st)
check("백그라운드(예약 작업)는 묻지 않고 실패 — 사용자가 직접 로그인해 두라는 안내",
      st.get("ok") is False and "백그라운드" in res and "직접 로그인" in res and not a.gui.pushed, res)
a._turn_local.cid = "c1"
a.gui.reply = True
res = llm.functions["browser_ask_login"]("테스트 메일")
req = a.gui.pushed[0][1]
check("카드에 kind·labels 가 실린다(chat.js 가 AI 탭에도 띄우고 버튼 글자를 바꾼다)",
      req["kind"] == "login" and req["labels"]["yes"] == "로그인 완료" and req["timeout"] == 300, req)
check("일반 승인 카드는 kind 가 비어 있다(예전과 같음)",
      (a.request_approval.__defaults__ or ())[-2:] == ("", None), a.request_approval.__defaults__)

print("=== 렌더러·Electron 배선 ===")
read = lambda f: open(f, encoding="utf-8").read()
ab, chat, mainjs, pre = (read("main/static/js/tabs/agent_browser.js"), read("main/static/js/chat/chat.js"),
                         read("electron_poc/main.js"), read("electron_poc/preload.js"))
check("AI 탭 partition: 로그인 유지 persist:mivis-agent / 격리 mivis-agent",
      "'persist:mivis-agent'" in ab and "'mivis-agent'" in ab and "wv.setAttribute('partition', partition)" in ab)
check("AI 탭 webview 는 팝업을 허용한다(없으면 새 탭 링크·로그인 팝업을 조용히 삼킨다 — 어디로 열지는 main.js)",
      "wv.setAttribute('allowpopups', '')" in ab)
check("프로필이 바뀌면 탭을 새로 만든다(partition 은 붙은 뒤 못 바꾼다)", "closeSlot(kind)" in ab
      and "w.partition !== partitionOf(profile)" in ab)
check("사용자의 MIVIS 브라우저 프로필은 쓰지 않는다", "persist:mivis-browser" not in ab.replace("(persist:mivis-browser)", ""))
check("주소창은 사람이 고칠 수 있다(로그인할 사이트로 직접)", "addr.readOnly = true" not in ab and "ev.isComposing" in ab)
check("아이콘 버튼은 툴팁 글자(data-tooltip)로도 판정", ab.count("data-tooltip") >= 4, ab.count("data-tooltip"))
check("AI 탭 위 카드: agentApprovalBanner / Done", "window.agentApprovalBanner" in ab and "window.agentApprovalBannerDone" in ab)
check("chat.js: web·login 카드는 AI 탭에도, 같은 reply 로", "req.kind === 'web' || req.kind === 'login'" in chat
      and "agentApprovalBanner(req, reply)" in chat and "agentApprovalBannerDone(r.id, r.status)" in chat)
check("chat.js: 버튼 글자를 labels 로", "L.yes || '승인'" in chat and "L.no || '거부'" in chat)
clear = mainjs[mainjs.index("ipcMain.handle('api:agent_login_clear'"):]
clear = clear[:clear.index("\n});") + 4]
check("로그인 지우기: AI partition 둘만 지운다(사용자 브라우저는 그대로)",
      "AGENT_PARTITIONS" in clear and "mivis-browser" not in clear and "clearStorageData" in clear, clear[:200])
check("AGENT_PARTITIONS 는 정확히 그 둘", "const AGENT_PARTITIONS = ['persist:mivis-agent', 'mivis-agent'];" in mainjs)
check("AI 탭의 새 탭 링크는 같은 웹뷰로(사용자 브라우저로 새지 않는다)",
      "if (isAgentWebContents(contents)) return sameView();" in mainjs)
check("AI 탭의 로그인 팝업(new-window)은 진짜 창 — opener 유지", "disposition === 'new-window' && isAgentWebContents(contents)" in mainjs)
check("그 팝업엔 MIVIS 창 이탈 가드를 걸지 않는다", "type === 'window' && isAgentWebContents(contents)" in mainjs)
check("preload: agent_login_clear 노출", "'agent_login_clear'" in pre)
html, st_js = read("main/static/index.html"), read("main/static/js/tabs/settings_tab.js")
check("설정 → AI 웹 작업: 로그인 유지·지우기", 'id="set-agentweb-keep"' in html and 'id="set-agentweb-clear"' in html)
check("설정 fill·collect 짝", "fillAgentWeb(_fullConfig)" in st_js and "next.agent_web.keep_login = _checked('set-agentweb-keep')" in st_js)
appsrc = app_source()
check("기본 config: agent_web.keep_login = True", '"agent_web": {' in appsrc and '"keep_login": True' in appsrc)
check("지시문: 로그인 화면이면 browser_ask_login, 비밀번호를 묻지 않는다",
      "browser_ask_login(site, reason)" in appsrc and "비밀번호를 묻지 말고" in appsrc)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
