# -*- coding: utf-8 -*-
"""작업 모드 1단계 — 쓰기 도구(write_file / edit_file)와 화면 승인(app.request_approval).

쓰기는 agent_tools 원칙 3-b 의 예외다. 그 예외가 **세 경계 안에서만** 열렸는지 본다:
  ① 범위: agent_workspace 하나 + deny-list   ② 사람: 매번 승인, 못 물으면 거부
  ③ 종류: 쓰기·고치기뿐 — 그리고 끌 수 있다(allow_write=false → 미등록)
실제 agent_workspace 는 사용자 폴더라 건드리지 않는다 — 임시 폴더로 바꿔 끼운다.
"""
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, ".")
from main.llm import agent_tools as at
from main.llm.llm_client import LLMClient, ToolFailure

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def raises(fn):
    try:
        fn()
        return None
    except ToolFailure as e:
        return str(e)


ROOT = Path(tempfile.mkdtemp()).resolve() / "agent_workspace"
ROOT.mkdir()
OUTSIDE = ROOT.parent / "outside.txt"
at.AGENT_FS_ROOT = ROOT              # _write_root() 는 호출 시점에 이 전역을 본다


class FakeApp:
    """승인 결과를 미리 정해 두는 앱. 무엇을 물었는지 기록한다."""

    def __init__(self, answer=True, on_ask=None):
        self.config = {"agent_fs": {}}
        self.answer, self.on_ask, self.asked = answer, on_ask, []

    def request_approval(self, action, summary, preview=""):
        self.asked.append((action, summary, preview))
        if self.on_ask:
            self.on_ask()
        return (True, "") if self.answer else (False, "사용자가 거부했습니다")


# ═══ ① 범위 ═══════════════════════════════════════════════════════════════
print("=== ① 범위: 작업 폴더 하나 + deny-list ===")
app = FakeApp()
r = raises(lambda: at.write_file("../outside.txt", "x", app=app))
check("'..' 로 작업 폴더를 벗어나면 거부", r and "작업 폴더" in r and not OUTSIDE.exists(), r)
r = raises(lambda: at.write_file(str(OUTSIDE), "x", app=app))
check("작업 폴더 밖 절대경로도 거부", r and not OUTSIDE.exists(), r)
for bad in (".env", "keys/server.pem", "config.json", ".ssh/id_ed25519"):
    r = raises(lambda: at.write_file(bad, "x", app=app))
    check("자격증명 이름은 작업 폴더 안이어도 거부: %s" % bad, r and "금지선" in r, r)
check("범위·이름에서 걸리면 **사람에게 묻지도 않는다**", app.asked == [])
(ROOT / "dir").mkdir()
check("폴더 자리에 파일을 쓰지 않는다", raises(lambda: at.write_file("dir", "x", app=app)))
check("읽기 화이트리스트를 넓혀도 쓰기 범위는 그대로",
      raises(lambda: at.write_file(str(OUTSIDE), "x",
                                   app=type("A", (FakeApp,), {"config": {"agent_fs": {
                                       "allowed_roots": [str(ROOT.parent)]}}})())))

# ═══ ② 사람 ═══════════════════════════════════════════════════════════════
print("=== ② 사람: 매번 승인 ===")
app = FakeApp(answer=True)
msg = at.write_file("notes/todo.md", "할 일\n- 장보기\n", app=app)
p = ROOT / "notes" / "todo.md"
check("승인되면 쓴다(없는 하위 폴더도 만든다)", p.read_text(encoding="utf-8") == "할 일\n- 장보기\n", msg)
check("새 파일 카드: 동작·경로·내용 미리보기",
      app.asked[-1][0] == "새 파일 만들기" and "notes/todo.md" in app.asked[-1][1]
      and "장보기" in app.asked[-1][2], app.asked[-1][:2])
check("임시 파일이 남지 않는다", not list(ROOT.rglob("*.mivis-tmp")))

app = FakeApp(answer=False)
r = raises(lambda: at.write_file("no.txt", "x", app=app))
check("거부되면 쓰지 않고 사유를 모델에게 돌려준다", r and "거부" in r and not (ROOT / "no.txt").exists(), r)

app = FakeApp(answer=True)
at.write_file("notes/todo.md", "할 일\n- 장보기\n- 운동\n", app=app)
check("덮어쓰기 카드는 diff 를 보인다",
      app.asked[-1][0] == "파일 덮어쓰기" and app.asked[-1][2].startswith("--- ")
      and "+- 운동" in app.asked[-1][2], app.asked[-1][2][:80])
n = len(app.asked)
m = at.write_file("notes/todo.md", "할 일\n- 장보기\n- 운동\n", app=app)
check("내용이 같으면 묻지도 쓰지도 않는다", len(app.asked) == n and "같아" in m, m)
check("너무 긴 내용은 거부",
      raises(lambda: at.write_file("big.txt", "x" * (at._MAX_WRITE_CHARS + 1), app=app)))

print("=== ② edit_file ===")
app = FakeApp(answer=True)
at.edit_file("notes/todo.md", "- 운동", "- 운동 30분", app=app)
check("한 곳 바꾸기", p.read_text(encoding="utf-8").endswith("- 운동 30분\n"))
check("고치기 카드는 diff", app.asked[-1][0] == "파일 고치기" and "+- 운동 30분" in app.asked[-1][2])
p.write_text("a\nb\na\n", encoding="utf-8")
n = len(app.asked)
r = raises(lambda: at.edit_file("notes/todo.md", "a", "z", app=app))
check("old_text 가 여러 곳이면 거부(어디를 바꿀지 모호)", r and "2곳" in r and len(app.asked) == n, r)
r = raises(lambda: at.edit_file("notes/todo.md", "없는문장", "z", app=app))
check("old_text 가 없으면 거부", r and "없습니다" in r, r)
check("없는 파일은 edit 대신 write 로", raises(lambda: at.edit_file("nope.md", "a", "b", app=app)))

# 승인을 기다리는 사이 파일이 바뀌면 카드에 보인 결과와 달라진다 — 쓰면 안 된다.
p.write_text("x = 1\n", encoding="utf-8")
app = FakeApp(answer=True, on_ask=lambda: p.write_text("x = 1\ny = 2\n", encoding="utf-8"))
r = raises(lambda: at.edit_file("notes/todo.md", "x = 1", "x = 9", app=app))
check("승인 대기 중 파일이 바뀌면 쓰지 않는다",
      r and "바뀌어" in r and p.read_text(encoding="utf-8") == "x = 1\ny = 2\n", r)

# ═══ ③ 등록 · 백그라운드 · 끄기 ════════════════════════════════════════════
print("=== ③ 등록 ===")


class Llm(LLMClient):
    pass


llm = Llm()
names = at._register_write_tools(llm, FakeApp())
check("write_file / edit_file / download_file 등록", names == ["write_file", "edit_file", "download_file"], names)
check("셋 다 requires_approval", all(llm.requires_approval(n) for n in names))
check("전용 그룹(files_write) — 턴별 노출을 따로 끌 수 있다",
      all(llm.function_meta[n]["group"] == "files_write" for n in names))
st = {}
res = llm._execute_function("write_file", {"path": "bg.txt", "content": "x"}, background=True, status=st)
check("백그라운드에선 실행 자체를 하지 않는다", st.get("reason") == "needs_approval"
      and not (ROOT / "bg.txt").exists(), res)
off = FakeApp()
off.config = {"agent_fs": {"allow_write": False}}
llm2 = Llm()
check("allow_write=false 면 등록하지 않는다(능력 부재로 복귀)",
      at._register_write_tools(llm2, off) == [] and "write_file" not in llm2.functions)
check("삭제·이동·실행 도구는 여전히 없다",
      not any(k in at.__dict__ for k in ("delete_file", "move_file", "run_command", "execute")))

# ═══ ④ request_approval — 진짜 MivisApp 메서드 ═════════════════════════════
print("=== ④ request_approval ===")
from main.app import MivisApp


class Gui:
    def __init__(self):
        self.pushed = []
        self.reply = None             # approvalRequest 를 받으면 이 값으로 누른다(None = 안 누름)

    def push_js(self, fn, payload):
        self.pushed.append((fn, payload))
        if fn == "approvalRequest" and self.reply is not None:
            threading.Timer(0.05, lambda: A._approval_reply(a, payload["id"], self.reply)).start()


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
        self.gui = Gui()


a = A()
okk, why = a.request_approval("새 파일 만들기", "x.txt")
check("화면 턴이 아니면(백그라운드) 묻지 않고 거부", not okk and "백그라운드" in why and not a.gui.pushed, why)
a._turn_local.cid = "c1"
a._call_sinks["c1"] = object()
okk, why = a.request_approval("새 파일 만들기", "x.txt")
check("통화 중인 대화는 묻지 않고 거부", not okk and "통화" in why and not a.gui.pushed, why)
a._call_sinks.clear()

a.gui.reply = True
okk, why = a.request_approval("새 파일 만들기", "x.txt", "내용")
req = a.gui.pushed[0]
check("그 턴의 탭(cid)에 카드를 띄운다", req[0] == "approvalRequest" and req[1]["cid"] == "c1", req)
check("승인을 누르면 True", okk, why)
check("결말을 카드에 알린다", a.gui.pushed[-1] == ("approvalResolve", {"id": req[1]["id"], "status": "approved"}))

a.gui.pushed.clear()
a.gui.reply = False
okk, why = a.request_approval("파일 고치기", "x.txt")
check("거부를 누르면 False + 사유", not okk and "거부" in why and a.gui.pushed[-1][1]["status"] == "denied", why)

a.gui.pushed.clear()
a.gui.reply = None
t0 = time.monotonic()
okk, why = a.request_approval("파일 고치기", "x.txt", timeout=0.3)
check("아무도 안 누르면 시간 초과로 거부", not okk and "승인이 없어" in why
      and a.gui.pushed[-1][1]["status"] == "expired" and time.monotonic() - t0 < 2, why)
late = A._approval_reply(a, a.gui.pushed[0][1]["id"], True)
check("시간 초과 뒤에 누른 승인은 무시된다", late.get("ok") is False, late)
check("대기 목록이 비워진다(누수 없음)", a._approvals == {})

# ═══ ⑤ 배선 ═══════════════════════════════════════════════════════════════
print("=== ⑤ 배선 ===")
src = {f: open(f, encoding="utf-8").read() for f in (
    "main/app.py", "main/gui/ws_gui.py", "main/gui/webview_gui.py",
    "electron_poc/preload.js", "main/static/js/chat/chat.js")}
check("app: 승인 콜백 등록", 'register_callback("approval_reply", self._approval_reply)' in src["main/app.py"])
check("app: chat_stream 동안 턴 cid 를 스레드에 둔다",
      "self._turn_local.cid = cid" in src["main/app.py"] and "self._turn_local.cid = None" in src["main/app.py"])
check("ws_gui._WS_RETURN 에 approval_reply", '"approval_reply"' in src["main/gui/ws_gui.py"])
check("webview_gui.JsApi.approval_reply", "def approval_reply(" in src["main/gui/webview_gui.py"])
check("preload WS_RETURN_METHODS 에 approval_reply", "'approval_reply'" in src["electron_poc/preload.js"])
js = src["main/static/js/chat/chat.js"]
blk = js[js.index("window.approvalRequest"):js.index("window.approvalResolve")]
check("chat.js: 승인 카드 렌더러", "window.approvalRequest" in js and "window.approvalResolve" in js)
check("chat.js: 미리보기에 innerHTML 을 쓰지 않는다(파일 내용이 HTML 로 해석되면 안 된다)",
      "innerHTML" not in blk and "innerHTML" not in js[js.index("function approvalPreview"):js.index("window.approvalRequest")])

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
