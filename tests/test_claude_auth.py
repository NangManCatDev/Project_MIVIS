# -*- coding: utf-8 -*-
"""Claude 구독 로그인 — MIVIS 안에서(main/llm/claude_auth.py · app._claude_auth · claude_account.js).

지키는 것:
  · 덱엔 대화형 터미널이 없다 — `claude auth login` 을 TTY 없이 띄워 주소를 탭으로 열고, 사람이 붙여 넣은 코드를 넘긴다.
  · 비밀번호는 MIVIS 가 보지 않는다(Anthropic 페이지에 사람이 넣는다). 로그인 주소(상태값 포함)는 오류 글에 내보내지 않는다.
  · 시스템 브라우저를 열지 않는다(BROWSER 를 막는다) — 덱엔 시스템 브라우저가 없다.
  · 틀린 코드면 CLI 가 끝나므로 '다시 눌러 주세요'(restart). 한 번에 하나만, 오래 두면 접는다.
  · 계정이 바뀌면 살아 있는 Claude 세션을 끊는다(옛 자격 증명) + 상태 점검 캐시를 버린다.
  · 각자 자기 계정으로(사용자 원칙).
시험은 네트워크 없이 가짜 CLI 로 한다(_cli_cmd 를 바꿔 끼움). 실제 CLI 로도 격리된 설정 폴더(CLAUDE_CONFIG_DIR)에서
주소 받기·틀린 코드·취소·로그아웃을 확인했다 — 실제 로그인은 건드리지 않았다(끝까지 로그인 상태 유지 확인).
"""
import logging
import os
import sys
import tempfile
import time

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:220]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()
FAKE = r'''
import json, os, sys
st = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "fake_login.json")
a = sys.argv[1:]
if a[:2] == ["auth", "status"]:
    if os.path.exists(st):
        d = json.load(open(st))
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": d["email"], "subscriptionType": "max", "orgName": "o"}))
    else:
        print(json.dumps({"loggedIn": False, "authMethod": "none"}))
elif a[:2] == ["auth", "logout"]:
    if os.path.exists(st):
        os.remove(st)
    print("Successfully logged out")
elif a[:2] == ["auth", "login"]:
    if os.environ.get("BROWSER") != "mivis-no-browser":
        print("BROWSER NOT BLOCKED"); sys.exit(3)
    sys.stdout.write("Opening browser to sign in...\nIf the browser didn't open, visit: "
                     "https://claude.com/cai/oauth/authorize?code=true&state=SECRET123\nPaste code here if prompted > ")
    sys.stdout.flush()
    code = sys.stdin.readline().strip()
    if code == "GOOD#state":
        json.dump({"email": "me@example.com"}, open(st, "w"))
        print("Login successful."); sys.exit(0)
    print("Login failed: Request failed with status code 400"); sys.exit(1)
'''

from main.llm import claude_auth as ca

cfg = tempfile.mkdtemp(prefix="mivis-claude-test-")
fake = os.path.join(cfg, "fake_claude.py")
open(fake, "w", encoding="utf-8").write(FAKE)
real_cmd = ca._cli_cmd
ca._cli_cmd = lambda: [sys.executable, fake]

print("=== 상태 · 로그인 · 로그아웃 (가짜 CLI) ===")
s0 = ca.status(cfg)
check("상태: 로그인 안 됨", s0 == {"ok": True, "loggedIn": False, "method": "none", "email": "", "subscription": "", "org": ""}, s0)
f = ca.LoginFlow(cfg)
r = f.start()
check("시작 → 로그인 주소(시스템 브라우저는 막음)", r.get("ok") and r["url"].startswith("https://claude.com/cai/oauth/authorize?"), r)
check("진행 중", f.running())
bad = f.submit("WRONG")
check("틀린 코드 → 사람 말 사유 + 처음부터(restart)", not bad["ok"] and bad.get("restart") and "코드가 맞지 않습니다" in bad["error"], bad)
check("오류 글에 로그인 주소·상태값이 없다", "SECRET123" not in bad["error"] and "oauth" not in bad["error"])
check("틀린 코드면 CLI 는 끝난다", not f.running())
check("끝난 뒤 코드를 넣으면 '다시 눌러'", f.submit("x").get("restart") is True)
check("빈 코드 · 여러 줄 코드는 넘기지 않는다", not f.submit("")["ok"] and "모양이 아닙니다" in f.submit("a\nb")["error"])
r2 = f.start()
good = f.submit("GOOD#state")
check("맞는 코드 → 로그인됨(계정·요금제)", good.get("ok") and good.get("loggedIn") and good["email"] == "me@example.com"
      and good["subscription"] == "max", good)
check("상태도 로그인됨", ca.status(cfg)["loggedIn"] is True)
f.start()
c = f.cancel()
check("취소하면 CLI 를 접는다", c == {"ok": True, "cancelled": True} and not f.running())
lo = ca.logout(cfg)
check("로그아웃", lo.get("ok") and lo.get("loggedIn") is False, lo)
f2 = ca.LoginFlow(cfg)
f2.start()
f2.start()                                                  # 두 번 눌러도 하나만
check("다시 시작하면 이전 시도를 접고 하나만", f2.running())
f2.cancel()

print("=== CLI 를 못 찾으면 ===")
ca._cli_cmd = lambda: []
check("상태: 사유", ca.status(cfg)["ok"] is False and "CLI" in ca.status(cfg)["error"])
check("시작: 사유", "CLI" in ca.LoginFlow(cfg).start()["error"])
ca._cli_cmd = lambda: [sys.executable, fake]

print("=== app._claude_auth ===")
from main.app import MivisApp
from main.features import service_check
from main.llm.llm_claude_code import ClaudeCodeLLMClient


class CC(ClaudeCodeLLMClient):
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class A:
    _claude_auth = MivisApp._claude_auth
    _after_claude_account_change = MivisApp._after_claude_account_change
    logger = logging.getLogger("t")

    def __init__(self):
        self.llm_client = CC()


_orig_status, _orig_logout, _orig_flow = ca.status, ca.logout, ca.LoginFlow
ca.status = lambda config_dir=None: _orig_status(cfg)
ca.logout = lambda config_dir=None: _orig_logout(cfg)
ca.LoginFlow = lambda config_dir=None: _orig_flow(cfg)
a = A()
check("status", a._claude_auth("status")["loggedIn"] is False)
check("code 를 먼저 보내면 '다시 눌러'", a._claude_auth("code", "x").get("restart") is True)
st = a._claude_auth("start")
check("start → 주소", st.get("ok") and "oauth/authorize" in st["url"])
service_check._cache.update(at=time.time(), result={"items": []})
g = a._claude_auth("code", "GOOD#state")
check("code → 로그인 + 살아 있는 Claude 세션을 끊는다", g.get("ok") and a.llm_client.closed == 1, (g, a.llm_client.closed))
check("상태 점검 캐시를 버린다(옛 '로그인 안 됨'을 보이지 않게)", service_check._cache["result"] is None)
check("logout → 세션 또 끊는다", a._claude_auth("logout").get("ok") and a.llm_client.closed == 2)
check("cancel(진행 중 없음)", a._claude_auth("cancel")["ok"] is True)
check("모르는 동작", a._claude_auth("hack")["ok"] is False)
ca.status, ca.logout, ca.LoginFlow, ca._cli_cmd = _orig_status, _orig_logout, _orig_flow, real_cmd

print("=== 다리 · 화면 ===")
appsrc, wv, ws, pre = app_source(), read("main/gui/webview_gui.py"), read("main/gui/ws_gui.py"), read("electron_poc/preload.js")
js, html, src = read("main/static/js/panels/claude_account.js"), read("main/static/index.html"), read("main/llm/claude_auth.py")
check("다리 네 곳 이름 일치", 'register_callback("claude_auth", self._claude_auth)' in appsrc and "def claude_auth(self, action: str, arg: str = \"\")" in wv
      and '"claude_auth",' in ws and "'claude_auth'," in pre)
check("코드 확인은 오래 걸린다 — 브리지 시간 넉넉히", "claude_auth: 150000" in pre)
check("시스템 브라우저를 열지 않는다", 'env["BROWSER"] = "mivis-no-browser"' in src)
check("윈도우 콘솔 창이 번쩍 뜨지 않게", "CREATE_NO_WINDOW" in src)
check("설정 → LLM → Claude 계정", 'id="cl-acct"' in html and 'id="cl-code"' in html and '<script src="js/panels/claude_account.js"></script>' in html)
check("주소는 브라우저 탭으로, 로그인되면 그 탭을 닫는다", "window.openBrowserTab(loginUrl, 'Claude 로그인')" in js and "closeLoginTab();" in js)
check("코드 칸: 한글 조합 중 Enter 는 가로채지 않는다", "if (e.isComposing || e.keyCode === 229) return;" in js)
check("로그아웃은 확인을 받는다", "confirm('Claude 계정에서 로그아웃할까요?" in js)
check("설정을 열 때 상태(30초에 한 번까지) — 이전 훅을 먼저", "if (pid === 'pane-settings') refresh(false);" in js and "if (_prev) {" in js)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
