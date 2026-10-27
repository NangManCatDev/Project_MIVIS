# -*- coding: utf-8 -*-
"""MIVIS 화면 리모컨(원칙 3-e) — 정해진 동작만, 화면을 아무 데나 누르는 능력은 없다.

지키는 것:
  · 도구는 열기·탭 전환/닫기·음악·모드뿐. 클릭·입력 도구가 없다.
  · 터미널·VS Code·설정은 열어 보여 주기까지 — 명령·입력·저장 없음(안내 문구로 사용자에게 넘긴다).
  · 대화·통화·설정·캐릭터 탭은 닫지 않는다. 사용자 브라우저에 임의 주소를 열지 않는다.
  · 예약 작업(백그라운드) 중엔 화면을 움직이지 않는다.
(실제 index.html 을 Electron 에 띄워 렌더러 동작을, 실구독 Claude 로 대화 조작을 따로 확인했다:
 설정→아침 브리핑 칸, 터미널은 열기만·명령은 사용자에게, 탭 전환·닫기, 대화 탭 닫기 거부, 공부 모드 — 5/5.)
"""
import json
import re
import sys
import threading

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.llm import agent_tools as at
from main.llm.llm_client import LLMClient

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:240]) if extra else ""))
    if not cond:
        ok = False


class G:
    def __init__(self, reply=None):
        self.calls, self.reply = [], reply

    def request(self, fn, *args, timeout=12.0):
        self.calls.append((fn,) + args)
        if self.reply is not None:
            return json.dumps(self.reply, ensure_ascii=False)
        action = args[0]
        base = {"ok": True, "active": {"n": 1, "label": "메인 대화", "kind": "chat", "active": True},
                "music": {"up": True, "playing": True, "title": "노래", "volume": 60}}
        if action == "state":
            base["tabs"] = [{"n": 1, "label": "메인 대화", "kind": "chat", "active": True},
                            {"n": 2, "label": "터미널", "kind": "terminal", "active": False}]
        if action == "open" and args[1].get("target") == "settings":
            base.update(section="아침 브리핑", active={"label": "설정", "kind": "settings"})
        return json.dumps(base, ensure_ascii=False)


class L(LLMClient):
    pass


class App:
    _turn_local = threading.local()

    def __init__(self, gui):
        self.gui = gui
        self.config = {"agent_fs": {}}


print("=== 등록 ===")
llm, gui = L(), G()
names = at._register_ui_remote_tools(llm, App(gui))
check("도구 5개(ui 그룹)", names == ["ui_state", "ui_open", "ui_tab", "ui_music", "ui_mode"]
      and all(llm.function_meta[n]["group"] == "ui" for n in names), names)
check("register_agent_tools 에 포함", "ui_open" in at.register_agent_tools(L(), App(G())))
check("클릭·입력 도구는 없다", not any(re.search(r"click|type|input|press|key", n) for n in names))
desc = " ".join(d["description"] for d in llm.function_definitions)
check("설명: 설정 저장·터미널 명령·승인 카드는 못 한다고 밝힌다",
      "설정 값 바꾸기·저장" in desc and "터미널 명령" in desc and "승인 카드" in desc)
check("설명: 닫을 수 있는 탭을 못박는다", "닫을 수 있는 것은" in desc and "대화·통화·설정·캐릭터 탭은 닫지" in desc)
from main.app import MivisApp  # noqa: E402
check("예약 작업 그룹에 ui 가 없다", "ui" not in MivisApp._SCHEDULE_GROUPS)

print("=== 동작 ===")
out = llm.functions["ui_state"]()
check("ui_state: 번호·종류·이름·지금 탭·음악", "1. [대화] 메인 대화  ← 지금" in out and "2. [터미널] 터미널" in out
      and "음악 재생 중 — 노래 · 음량 60" in out, out)
out = llm.functions["ui_open"]("settings", "아침 브리핑")
check("설정 열기: 칸까지 + 저장은 사용자 몫", "'아침 브리핑' 칸" in out and "사용자가 직접" in out, out)
check("…렌더러로 간 것은 정해진 동작 하나", gui.calls[-1] == ("mivisRemote", "open", {"target": "settings", "section": "아침 브리핑"}))
out = llm.functions["ui_open"]("terminal")
check("터미널: 열기만 — 명령은 사용자가", "명령 실행·입력은 사용자가 직접" in out, out)
n = len(gui.calls)
st = {}
res = llm._execute_function("ui_open", {"target": "exit"}, status=st)
check("목록에 없는 대상은 렌더러에 가기 전에 거부", st.get("ok") is False and len(gui.calls) == n and "열 수 있는 것" in res, res)
res = llm._execute_function("ui_tab", {"action": "delete", "tab": "1"}, status=st)
check("탭 동작은 switch/close 뿐", st.get("ok") is False and "switch 또는 close" in res)
res = llm._execute_function("ui_music", {"action": "seek"}, status=st)
check("음악 동작도 정해진 것만", st.get("ok") is False)

llm2, gui2 = L(), G(reply={"ok": False, "error": "'메인 대화' 탭은 닫지 않습니다(대화가 사라집니다)"})
at._register_ui_remote_tools(llm2, App(gui2))
res = llm2._execute_function("ui_tab", {"action": "close", "tab": "1"}, status=st)
check("렌더러의 거부 사유가 그대로 모델에게(실패로 기록)", st.get("ok") is False and "닫지 않습니다" in res, res)

app = App(G())
llm3 = L()
at._register_ui_remote_tools(llm3, app)
App._turn_local.background = True
try:
    res = llm3._execute_function("ui_open", {"target": "settings"}, status=st)
finally:
    App._turn_local.background = False
check("예약 작업(백그라운드) 중엔 화면을 움직이지 않는다", st.get("ok") is False and "예약 작업 중" in res
      and not app.gui.calls, res)

print("=== 렌더러(ui_remote.js) ===")
js = open("main/static/js/core/ui_remote.js", encoding="utf-8").read()
code = "\n".join(l for l in js.splitlines() if not l.strip().startswith(("//", "*", "/*")))
check("화면을 누르거나 쓰는 길이 없다(sendInputEvent·insertText·값 대입·승인 카드)",
      not re.search(r"sendInputEvent|insertText|\.value\s*=|approval|ap-yes", code), re.findall(r"sendInputEvent|insertText|\.value\s*=|approval", code))
check("click() 은 정해진 버튼에만(설정 칸 머리글·새 대화·탭 닫기 ×)",
      sorted(set(re.findall(r"(\w+)\.click\(\)", code))) == ["b", "head", "x"], re.findall(r"(\w+)\.click\(\)", code))
m = re.search(r"var CLOSABLE = \{([^}]*)\}", js)
closable = set(re.findall(r"(\w+):", m.group(1))) if m else set()
check("닫을 수 있는 종류에 대화·통화·설정·캐릭터가 없다", closable and not closable & {"chat", "call", "settings", "character"},
      closable)
check("사용자 브라우저에 임의 주소를 열지 않는다(앱 타일만)", "openBrowserTab" not in code and "args.url" not in code)
check("index.html 에 실린다", '<script src="js/core/ui_remote.js"></script>' in open("main/static/index.html", encoding="utf-8").read())
check("앱 지시문: 화면 다루기 안내", "[MIVIS 화면 다루기]" in app_source())

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
