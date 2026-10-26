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
html, css, intro, boot = (read("main/static/index.html"), read("main/static/style.css"),
                          read("main/static/boot_intro.js"), read("main/static/boot_screen.js"))

ls = html.index('<div id="loading-screen"')
check("인트로는 부팅 화면 안, 진단 HUD(.bs-app)보다 앞(마크업 — 첫 페인트부터 덮는다)",
      ls < html.index('<div id="boot-intro"') < html.index('<div class="bs-app">'))
check("boot_intro.js 가 boot_screen.js 보다 먼저 실린다",
      html.index('<script src="boot_intro.js"></script>') < html.index('<script src="boot_screen.js"></script>'))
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
check("기본 모양이 최종 모습 — 그리기 애니메이션은 처음 상태를 keyframe 으로 만든다",
      "stroke-dashoffset: 0;" in css[css.index(".bi-logo path"):css.index(".bi-hex")]
      and "@keyframes bi-draw { 0% { stroke-dashoffset: 100; opacity: 0; }" in css)
check("움직임 줄이기면 효과음도 내지 않는다", "prefers-reduced-motion: reduce" in intro and "if (!reduce) playIntroSound();" in intro)
check("효과음은 알림음 음량·음소거를 따른다", "mivis.audio.chimeVol" in intro and "mivis.audio.chimeMuted" in intro)
check("자동재생이 막히면 조용히(실패해도 부팅에 영향 없음)", "ctx.state !== 'running'" in intro)
check("D 로 진단 화면, 한글 조합 중 키는 무시", "toggleDetails" in intro and "e.isComposing || e.keyCode === 229" in intro
      and "'ㅇ'" in intro)
check("스팀 자산을 쓰지 않는다(파일·주소 없음)", not re.search(r"steam[^\s]*\.(png|svg|webm|mp4|wav|ogg)|steampowered", intro + css + html, re.I))

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
