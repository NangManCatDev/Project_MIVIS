# -*- coding: utf-8 -*-
"""부팅 인트로(빅픽처식) — 진단 HUD 위에 덮인 막. 부팅 기능은 하나도 없애지 않는다.

지키는 것:
  · 첫 페인트부터 덮는다(마크업) — 뒤의 진단 HUD 가 한 번 비치지 않게.
  · 진행은 boot_screen.js 가 알려 주고(step), 필수 실패·45초 초과면 인트로를 걷어 진단 화면(다시 시도·로그)을 보인다.
  · 진입은 boot_screen.js 의 enter() 그대로(세컨드 화면 동기화 포함) — 인트로는 같이 걷힐 뿐.
  · 인트로가 터져도 부팅은 계속된다(try/catch).
  · 움직임 줄이기: 기본 모양이 최종 모습이라 애니메이션이 꺼져도 로고가 보인다. 효과음도 안 낸다.
  · 효과음은 알림음 음량·음소거 설정을 따른다. 스팀 그림·소리를 쓰지 않는다(직접 합성).
(실제 index.html 을 Electron 에 띄워 시간대별로 찍어 확인: 빛줄기 → 로고 그려짐 → 번쩍 → 대기('음성 엔진 준비 중')
 → 진입 시 확대·소멸, 필수 실패면 인트로가 걷히고 진단 화면이 보임.)
"""
import re
import sys

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:200]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()
html, css, intro, boot = (read("main/static/index.html"), read("main/static/css/style.css"),
                          read("main/static/js/core/boot_intro.js"), read("main/static/js/core/boot_screen.js"))
icss = read("main/static/css/intro.css")
shtml, scss, sboot = read("main/static/second.html"), read("main/static/css/second.css"), read("main/static/js/second/second_boot.js")

ls = html.index('<div id="loading-screen"')
check("인트로는 부팅 화면 안, 진단 HUD(.bs-app)보다 앞(마크업 — 첫 페인트부터 덮는다)",
      ls < html.index('<div id="boot-intro"') < html.index('<div class="bs-app">'))
check("boot_intro.js 가 boot_screen.js 보다 먼저 실린다",
      html.index('<script src="js/core/boot_intro.js"></script>') < html.index('<script src="js/core/boot_screen.js"></script>'))
check("로고 그라데이션은 userSpaceOnUse(세로선이 사라지지 않게)", 'gradientUnits="userSpaceOnUse"' in html)

check("boot_screen → 인트로 알림은 한 함수(try/catch — 연출이 부팅을 막지 않는다)",
      re.search(r"function intro\(method, arg\) \{\s*try \{", boot) is not None)
check("진행: 단계 시작과 남은 단계 대기 때 step", boot.count("intro('step',") == 2)
check("필수 실패면 진단 화면을 보인다(다시 시도가 거기 있다)", "intro('reveal', names(hard) + ' 실패')" in boot)
check("45초 초과도 진단 화면으로", "intro('reveal', '오래 걸리고 있습니다')" in boot)
check("진입은 enter() 에서 — 세컨드 화면 동기화(mivis:boot-entering)는 그대로",
      "intro('leave');" in boot and "mivis:boot-entering" in boot)

check("인트로가 덮는 동안 뒤 HUD 는 그리지 않는다, 걷히면(hidden) 보인다",
      '#loading-screen:has(#boot-intro:not([data-phase="hidden"])) .bs-app { visibility: hidden; }' in css)
check("인트로 스타일은 공용 intro.css 하나(.bi-intro) — 두 화면이 링크한다",
      ".bi-intro {" in icss and "#boot-intro {" not in css and '<link rel="stylesheet" href="css/intro.css">' in html
      and '<link rel="stylesheet" href="css/intro.css">' in shtml)
check("기본 모양이 최종 모습 — 그리기 애니메이션은 처음 상태를 keyframe 으로 만든다",
      "stroke-dashoffset: 0;" in icss[icss.index(".bi-logo path"):icss.index(".bi-hex")]
      and "@keyframes bi-draw { 0% { stroke-dashoffset: 100; opacity: 0; }" in icss)
check("움직임 줄이기면 효과음도 내지 않는다", "prefers-reduced-motion: reduce" in intro and "if (opts.sound && !reduce) playIntroSound();" in intro)
check("효과음은 알림음 음량·음소거를 따른다", "mivis.audio.chimeVol" in intro and "mivis.audio.chimeMuted" in intro)
check("자동재생이 막히면 조용히(실패해도 부팅에 영향 없음)", "ctx.state !== 'running'" in intro)
check("D 로 진단 화면, 한글 조합 중 키는 무시", "toggleDetails" in intro and "e.isComposing || e.keyCode === 229" in intro
      and "'ㅇ'" in intro)
check("스팀 자산을 쓰지 않는다(파일·주소 없음)",
      not re.search(r"steam[^\s]*\.(png|svg|webm|mp4|wav|ogg)|steampowered", intro + css + icss + html + shtml, re.I))

print("=== 상태 문구 ===")
import subprocess  # noqa: E402
js = ("eval(require('fs').readFileSync('main/static/js/core/boot_intro.js','utf8').replace(\"'use strict';\",''));")
probe = ("global.window={};global.document={getElementById:function(){return null}};" + js +
         "var f=window.MivisIntro.statusText;console.log(JSON.stringify(['언어 모델','기동 준비','브리지 연결','메인 화면 준비',"
         "'설정 로드','지표 구독','대화 기억','이미 중'].map(f)))")
try:
    out = subprocess.run(["node", "-e", probe], capture_output=True, text=True, encoding="utf-8", timeout=20).stdout.strip()
    got = __import__("json").loads(out)
except Exception as e:
    got = ["node 실행 실패: %s" % e]
check("말이 겹치지 않는다('기동 준비 준비 중' 없음)", got == ["언어 모델 준비 중", "기동 준비 중", "브리지 연결 중",
      "메인 화면 준비 중", "설정 로드 중", "지표 구독 중", "대화 기억 준비 중", "이미 중"], got)

print("=== 세컨드 화면 ===")
check("세컨드 인트로는 게이트 안, 단계 목록(.sgbox)보다 앞(첫 페인트부터 덮는다)",
      shtml.index('<div class="sgate"') < shtml.index('<div id="second-intro" class="bi-intro"') < shtml.index('<div class="sgbox">'))
check("세컨드 소제목은 SECOND SCREEN, 그라데이션 userSpaceOnUse",
      '<div class="bi-sub">SECOND SCREEN</div>' in shtml and shtml.count('gradientUnits="userSpaceOnUse"') == 1)
check("boot_intro.js 가 second_boot.js 보다 먼저(CSP: 인라인 스크립트 없음)",
      shtml.index('<script src="js/core/boot_intro.js"></script>') < shtml.index('<script src="js/second/second_boot.js"></script>')
      and "<script>" not in re.sub(r"<!--.*?-->", "", shtml, flags=re.S))
check("세컨드는 소리 없이 붙는다(두 창이 같이 울리면 겹친다)", "MivisIntro.mount(introEl, { sound: false })" in sboot)
check("메인 화면에만 저절로 붙는다(#boot-intro)", "var mainEl = document.getElementById('boot-intro');" in intro
      and "window.MivisBootIntro = mount(mainEl, { sound: true })" in intro)
check("세컨드: 단계 시작 → step, 연결 실패 → reveal(분기 버튼), 대시보드 열림 → leave",
      "introCall('step', s.n)" in sboot and "introCall('reveal', reason)" in sboot and "introCall('leave')" in sboot)
check("세컨드 인트로 호출도 try/catch — 연출이 연결을 막지 않는다",
      re.search(r"function introCall\(method, arg\) \{\s*try \{", sboot) is not None)
check("인트로가 덮는 동안 게이트 내용은 그리지 않는다, 걷히면 보인다",
      '.sgate:has(.bi-intro:not([data-phase="hidden"])) .sgbox { visibility: hidden; }' in scss)
check("인트로의 D 는 뒤로 새지 않는다(세컨드에선 D 가 '기기 보기' 단축키)", "e.stopPropagation();" in intro)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
