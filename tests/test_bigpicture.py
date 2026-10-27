# -*- coding: utf-8 -*-
"""빅픽처 모드 — 지금 화면을 큰 탭·홈 선반으로 보이는 방식(bigpicture.js / bigpicture.css).

지키는 것:
  · 새 화면이 아니라 body.bp 한 줄 — 탭(#shell-tabs)·pane·웹뷰는 그대로 돈다. 켜고 꺼도 잃는 게 없다.
  · 홈은 무대를 **덮을 뿐** 숨기지 않는다(visibility:hidden 은 AI 탭 웹뷰 입력을 버린다).
  · 홈 값은 실제 브리지에서 읽는다. 예약 작업 목록은 새 브리지 schedule_list(읽기만) — 네 곳 이름 일치.
  · 마우스로 쓰는 판 — 단축키를 새로 걸지 않는다. 덮개는 바깥을 누르면 닫힌다.
  · 창 닫기는 각 탭의 × 를 그대로 누른다(터미널 정리·확인 창 같은 각자의 처리).
(실제 index.html 을 Electron 에 띄워 마우스로 확인: 켜기 → 홈 6줄 → 앱 타일로 설정 → 홈 알약 → 대화 카드로
 다시 열기 → 열린 창 → 빠른 메뉴 → ☰ → 데스크톱으로 → 다시 켜고 새로 띄우면 홈으로 시작, 콘솔 오류 0.)
"""
import logging
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:200]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()
html, js, css = read("main/static/index.html"), read("main/static/js/core/bigpicture.js"), read("main/static/css/bigpicture.css")
appsrc, wv, ws, pre = (app_source(), read("main/gui/webview_gui.py"), read("main/gui/ws_gui.py"),
                       read("electron_poc/preload.js"))

print("=== 붙이기 ===")
check("상단바에 빅픽처 단추(#btn-bp)", 'id="btn-bp"' in html and 'title="빅픽처 모드"' in html)
check("bigpicture.css 는 style.css 뒤(같은 선택자를 이긴다)",
      html.index('href="css/style.css"') < html.index('href="css/bigpicture.css"'))
check("bigpicture.js 는 focus_mode.js 뒤(켤 때 집중 모드를 끈다)",
      html.index('<script src="js/core/focus_mode.js"></script>') < html.index('<script src="js/core/bigpicture.js"></script>'))
check("켜고 끄는 길: TV 단추 · '데스크톱 모드' 단추 · ☰ 메뉴", "$('btn-bp')" in js and "'데스크톱 모드로 돌아가기'" in js
      and "item(IC.desk, '데스크톱 모드로'" in js)
check("모드는 기억한다(mivis.ui.bigpicture, try/catch)", "'mivis.ui.bigpicture'" in js
      and "try { return localStorage.getItem(k); } catch" in js)
check("부팅이 끝나면 홈으로 다시 시작(부팅 중 탭 활성화가 홈을 걷어도)", "'mivis:boot-done'" in js and "__mivisBootDone" in js)

print("=== 화면을 바꾸지 않고 보이는 방식만 ===")
check("body.bp 하나로 — 좌측·위젯·독을 걷고 무대가 창을 다 쓴다(집중 모드와 같은 접기)",
      "body.bp .lcol, body.bp .col-tm, body.bp .col-wg, body.bp .dock { display: none; }" in css
      and "body.bp .main > .stage { grid-column: 1; }" in css)
check("탭은 진짜 #shell-tabs — 알약은 모양만(.shell-tab 계약 유지)", "body.bp .shell-tab" in css
      and "#shell-tabs .shell-tab" in js)
check("홈은 .app 안(상단바 z 20 아래 — 알림 팝오버가 위로 뜬다)", "var app = document.querySelector('.app');" in js
      and re.search(r"body\.bp\.bp-home #bp-home \{[^}]*z-index: 5;", css) is not None)
check("홈이 떠도 무대를 숨기지 않는다(웹뷰 입력 보존)",
      not re.search(r"body\.bp(\.bp-home)? \.(stack|main|stage)[^{]*\{[^}]*visibility:\s*hidden", css))
check("탭이 바뀌면(activatePane) 홈을 걷는다 — 이전 훅을 먼저 부른다",
      "var _prevPaneHook = window.__onPaneChange;" in js and "if (on) { hideHome(); onTabsChanged(); }" in js)
check("켤 때 학습 모드 → 메인, 집중 모드 끔", "window.setMode('main')" in js and "window.MivisFocus.set(false)" in js)
check("레이아웃이 바뀌면 resize 를 쏜다(Live2D 캔버스가 크기를 다시 잰다)", "new Event('resize')" in js)
check("body 상태 클래스와 부품 클래스가 겹치지 않는다(bp-sw = 열린 창 덮개)",
      not re.search(r"(^|[\s,}])\.bp-sw\s*[{:]", css))

print("=== 대화 화면 ===")
check("대화 열은 캐릭터 몫을 뺀 자리의 가운데(데스크톱은 1100px 상한으로 왼쪽에 붙어 가운데가 빈다)",
      "body.bp #chat-scroll, body.bp .chat-scroll { inset: 70px var(--char-w) 118px 0;" in css
      and "max-width: var(--bp-readw); margin: 0 auto;" in css)
check("글씨는 화면을 따라 큰다(--fs-7 은 말풍선 전용 토큰)", "--fs-7: clamp(23px, 1.2vw, 30px);" in css)
check("열 상한은 읽기 폭 기준(약 50자)", "--bp-readw: 1500px;" in css)
check("화자명·시각·입력도 본문에 비례", "calc(var(--fs-7) * .66)" in css and "calc(var(--fs-7) * .8)" in css)
check("입력바는 대화 열과 같은 축", "body.bp #input-area { left: 0; width: calc(100% - var(--char-w));" in css
      and re.search(r"body\.bp \.inp \{[^}]*max-width: var\(--bp-readw\); margin: 0 auto;", css) is not None)
check("듣는 중 표시는 빅픽처 마이크 색에 가려지지 않는다",
      'body.bp #btn-voice[aria-pressed="true"], body.bp #btn-voice.listening { background: var(--me);' in css)
check("rem 카드(승인·작업 흐름)는 zoom 으로, 지도는 확대하지 않는다",
      "body.bp .chat-area .approval-card" in css and "zoom: 1.3" in css and "leaflet" not in css.split("zoom: 1.3")[0].split("\n")[-1])
check("표정 스트립은 집중 모드처럼 내린다", "body.bp .tools { display: none; }" in css)

print("=== 마우스 전용 ===")
check("새 단축키 없음(keydown 을 듣지 않는다)", "keydown" not in js and "keyup" not in js)
check("덮개(scrim)·열린 창 빈 곳을 누르면 닫힌다", "scrim.addEventListener('click', closeAll)" in js
      and "e.target.closest('.bp-swc'))) closeAll();" in js)
check("창 닫기는 그 탭의 × 를 그대로 누른다", "t.close.click();" in js)
check("단추 안에 단추를 넣지 않는다(열린 창 카드는 div role=button)",
      "var c = el('div', 'bp-t bp-swc'" in js and "c.setAttribute('role', 'button');" in js)

print("=== 홈 값은 실제 브리지에서 ===")
for m in ("weather", "calendar_today", "tasks_list", "schedule_list", "service_check", "briefing_now"):
    check("브리지 사용: " + m, "'%s'" % m in js)
check("세션은 shell.js 의 목록·열기 함수 그대로", "window.refreshSessionPanel" in js and "window.openSessionById" in js)
check("앱 타일은 launchApp(사용 기록·폴백이 같이 돈다)", "window.launchApp(a.id)" in js)
check("못 읽으면 사유를 쓴다(지어내지 않는다)", "cal.reason ||" in js and "tk.reason ||" in js
      and "'점검하지 못했습니다 — '" in js)
check("상태 점검은 무겁다 — 10분에 한 번, '다시 점검'은 사람이", "SVC_STALE_MS = 10 * 60 * 1000" in js
      and "loadSvc(true)" in js)
check("원 안의 얼굴은 사용자 아바타가 먼저(설정 → 사용자 정보)", "if (u.hasAvatar && u.avatarUrl) want = u.avatarUrl;" in js)
check("아바타를 바꾸면(setUserProfile 푸시) 홈 얼굴도 바로 — 원본을 먼저 부른다",
      "var _setUser = window.setUserProfile;" in js and "_setUser.apply(this, arguments)" in js)
check("아바타 경로는 setAttribute 로만(사용자 입력)", "img.setAttribute('src', want)" in js)
check("Live2D 가 무대를 그리면 캐릭터 그림 대신 구슬(무대와 다른 인물을 보이지 않는다)", "MivisLive2D.active()" in js)
check("데스크톱 5열 기준 해상도 안내는 빅픽처에서 숨긴다", "body.bp .res-note { display: none !important; }" in css)
check("데이터 글자는 textContent 로(innerHTML 은 정적 SVG 뿐)",
      not re.search(r"innerHTML\s*=\s*[^;]*(\.title|\.label|\.detail|\.text|\.when|\.reason)", js))

print("=== schedule_list 브리지 — 네 곳 이름 일치 ===")
check("app: register_callback", 'self.gui.register_callback("schedule_list", self._schedule_list)' in appsrc)
check("webview_gui: JsApi.schedule_list", "def schedule_list(self) -> dict:" in wv)
check("ws_gui: _WS_RETURN", '"schedule_list",' in ws)
check("preload: WS_RETURN_METHODS", "'schedule_list'," in pre)

print("=== app._schedule_list ===")
from main.app import MivisApp
from main.features.scheduler import TaskScheduler


class A:
    _schedule_list = MivisApp._schedule_list
    logger = logging.getLogger("t")

    def __init__(self, sch):
        self.task_scheduler = sch


sch = TaskScheduler(Path(tempfile.mkdtemp()) / "s.json", run_fn=lambda t: None)
b = sch.add("아침 브리핑", "", {"kind": "daily", "time": "08:00", "days": list(range(7))}, builtin="briefing")
w = sch.add("가격 확인", "RTX 가격 보고 알려 줘", {"kind": "weekly", "time": "09:00", "days": [0, 3]})
off = sch.add("꺼진 일", "x", {"kind": "interval", "minutes": 30})
sch.tasks[2]["enabled"] = False
sch.tasks[1]["last_result"] = "조건 미충족 " * 40
r = A(sch)._schedule_list()
check("ok + 3개", r["ok"] and len(r["tasks"]) == 3, r)
t0 = r["tasks"][0]
check("필드: id·title·when·next_run·last_run·last_result·enabled·builtin",
      set(t0) == {"id", "title", "when", "next_run", "last_run", "last_result", "enabled", "builtin"}, sorted(t0))
check("사람 말 일정(scheduler.describe)", {x["when"] for x in r["tasks"]} >= {"매일 08:00", "매주 월,목 09:00", "30분마다"},
      [x["when"] for x in r["tasks"]])
check("켜진 것 먼저, 꺼진 것은 맨 뒤", r["tasks"][-1]["title"] == "꺼진 일" and not r["tasks"][-1]["enabled"])
check("켜진 것끼리는 다음 실행이 이른 순", r["tasks"][0]["next_run"] <= r["tasks"][1]["next_run"])
check("브리핑 표시(builtin)", [x["builtin"] for x in r["tasks"] if x["title"] == "아침 브리핑"] == ["briefing"])
check("지난 결과는 200자까지", all(len(x["last_result"]) <= 200 for x in r["tasks"]))
check("프롬프트(사용자 지시 원문)는 내보내지 않는다", "prompt" not in t0)
r2 = A(None)._schedule_list()
check("스케줄러가 없으면 사유 + 빈 목록", r2 == {"ok": False, "error": "스케줄러 없음", "tasks": []}, r2)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
