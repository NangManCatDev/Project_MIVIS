# -*- coding: utf-8 -*-
"""설정 탭 TTS 모델 콤보 — '둘 다 도착하면 채운다' 관문이 파일 범위에 있어야 한다.

예전엔 _gotTtsModels·_maybeFillTts 가 doLoad() 안의 지역이었는데 loadTtsModels()(doLoad 밖, '새로고침'
단추도 부른다)가 그것을 써서 서버 목록이 도착하는 순간 ReferenceError 로 죽었다(692ed95 부터). 결과:
모델·체크포인트·스타일 콤보가 늘 비었고, 상태 줄은 연결됐는데도 '연결 안 됨' 이었다.
(실제 index.html 을 Electron 에 띄워 확인: 서버 목록이 config 보다 먼저 와도 저장된 Yuuka / Yuuka-e25.ckpt /
 Happy 를 골랐고, 다른 모델을 고르면 하위 콤보가 따라가며, 새로고침도 동작했다. 고치기 전엔 빈 콤보 + 오류.)
"""
import re
import sys

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:200]) if extra else ""))
    if not cond:
        ok = False


js = open("main/static/js/tabs/settings_tab.js", encoding="utf-8").read()
do_load = js[js.index("function doLoad()"):js.index("function loadTtsModels()")]
load_models = js[js.index("function loadTtsModels()"):]
load_models = load_models[:load_models.index("\n    }\n") + 6]
decl = js.index("var _gotConfig = false, _gotTtsModels = false;")

check("관문 변수는 파일 범위에 한 번 선언된다", js.count("var _gotConfig") == 1 and js.count("_gotTtsModels = false;") == 2
      and decl < js.index("function doLoad()"))
check("_maybeFillTts 도 파일 범위(doLoad 안에 다시 정의하지 않는다)", js.count("function _maybeFillTts") == 1
      and "function _maybeFillTts" not in do_load)
check("doLoad 는 다시 불러올 때 둘 다 처음부터 센다(재선언 없이 대입)",
      re.search(r"\n\s+_gotConfig = false;\n\s+_gotTtsModels = false;", do_load) and "var _got" not in do_load)
check("loadTtsModels 의 세 갈래(없음·성공/실패·예외) 모두 관문을 통과시킨다",
      load_models.count("_gotTtsModels = true; _maybeFillTts();") == 3, load_models.count("_gotTtsModels = true"))
check("저장은 목록을 못 받았으면 TTS 선택을 건드리지 않는다(관문 유지)", "if (_ttsModels.length) {" in js)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
