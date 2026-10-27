# -*- coding: utf-8 -*-
"""폰 페어링 QR + 폰 연결 자가진단.

왜 이 둘이 한 파일인가
----------------------
같은 사고에서 나왔다. 폰이 PC 에 못 닿을 때 화면에는 "PC 에 닿지 않음" 한 줄만 뜨는데,
실제 원인은 넷이었다 — 게이트웨이가 loopback 만 청취, Windows 방화벽 차단, 폰 주소가
loopback, 포트 누락. 넷 다 같은 문장으로 뭉개졌고 하나씩 벗겨 내는 데 몇 시간이 걸렸다.

  · 진단(diagnose)  — 그 넷을 **폰 없이 PC 에서** 갈라 본다.
  · 페어링 QR       — 주소·토큰을 손으로 옮겨 적는 단계를 없애 뒤의 둘을 아예 막는다.

그래서 이 검사들이 보는 것은 "동작하는가" 가 아니라 **"틀렸을 때 그걸 말하는가"** 다.
QR 은 특히 조심한다 — 그림은 언제나 그럴듯해 보이므로, 만든 것을 **되읽어** 본다.
"""
import base64
import io
import json
import logging
import os
import sys

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py

from main.mobile import mobile_pair as P  # noqa: E402
from main.mobile.mobile_gateway import MobileGateway, _firewall_state   # noqa: E402

logging.disable(logging.CRITICAL)
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


URL = "http://100.111.107.68:8138"
TOKEN = "Kx7-abc_DEF" * 4          # token_urlsafe 처럼 - 와 _ 가 섞인 44자


def _png_of(res):
    return base64.b64decode(res["data_url"].split(",", 1)[1])


print("=== ① 딥링크 ===")
link = P.pair_url(URL, TOKEN)
check("스킴·호스트가 매니페스트와 같다", link.startswith("mivis://pair?"), link[:24])
check("주소를 퍼센트 인코딩한다(: 와 / 가 그대로 나가면 스캐너마다 다르게 잘린다)",
      "%3A%2F%2F" in link, link[:60])
check("토큰이 통째로 들어간다", "t=" + TOKEN in link or ("t=" + TOKEN.replace("_", "_")) in link)

print("=== ② QR — 만든 것을 되읽어 본다 ===")
res = P.build(URL, TOKEN)
check("만들어진다", res.get("ok"), res.get("error"))
check("데이터 URI 로 준다(토큰 담긴 그림을 디스크에 남기지 않는다)",
      res["data_url"].startswith("data:image/png;base64,"))
check("**되읽으면 원문이 그대로 나온다**", P.decode_png(_png_of(res)) == link)
check("응답에 토큰이 그림 밖으로 새지 않는다",
      TOKEN not in json.dumps({k: v for k, v in res.items() if k != "data_url"}))

# 길이가 다른 입력에서도 — QR 버전이 올라가면서 깨지기 쉬운 곳이다.
for u, t in ((URL, "a" * 24), ("http://100.64.255.255:65535", "z" * 64),
             ("http://mivis.tail12fc6c.ts.net:8138", "q" * 43)):
    r = P.build(u, t)
    check("왕복: %s (토큰 %d자)" % (u.split("//")[1], len(t)),
          r.get("ok") and P.decode_png(_png_of(r)) == P.pair_url(u, t))

print("=== ③ 여백을 직접 두르지 않는다 ===")
# cv2 인코더 출력에는 규격 여백 4모듈이 이미 있다(33모듈 QR 이 41×41). 거기 더 두르면
# 디텍터가 오히려 못 찾는다 — 실측으로 확인했고, 되읽기 검사가 그걸 잡는다.
src = io.open("main/mobile/mobile_pair.py", encoding="utf-8").read()
check("**PNG 에 여백을 굽지 않는다**(화면 테두리는 CSS 로 준다)",
      "np.pad" not in src and "QUIET" not in src)
css = io.open("main/static/css/style.css", encoding="utf-8").read()
check("대신 CSS 가 흰 테두리를 준다(어두운 패널 위에서 스캔되도록)",
      ".mob-qr-img" in css and "background: #fff" in css.split(".mob-qr-img")[1][:220])

print("=== ④ 못 만들 때는 이유를 말한다 ===")
check("주소가 없으면", P.build("", TOKEN)["ok"] is False)
check("주소 없음 사유가 사람 말이다", "주소" in P.build("", TOKEN)["error"])
check("토큰이 없으면", P.build(URL, "")["ok"] is False)
check("토큰 없음 사유가 어디를 볼지 짚는다", "mobile.token" in P.build(URL, "")["error"])

print("=== ⑤ 자가진단 — 폰 없이 PC 에서 ===")


class _App:
    def __init__(self, mobile):
        self.config = {"mobile": mobile}


gw = MobileGateway(_App({"enabled": True, "token": "t" * 30, "bind": "127.0.0.1"}), None)
d = gw.diagnose()
for key in ("enabled", "running", "bind", "port", "tailnet_ip", "phone_url",
            "loopback_only", "firewall"):
    check("진단에 %s 가 있다" % key, key in d)
check("**loopback 바인딩을 짚는다**(폰에서 무슨 주소를 넣어도 안 닿는 상태)",
      d["loopback_only"] is True)
check("게이트웨이가 안 떴으면 running=False", d["running"] is False)

gw2 = MobileGateway(_App({"enabled": False}), None)
check("꺼져 있으면 그렇게 말한다", gw2.diagnose()["enabled"] is False)
gw3 = MobileGateway(_App({"enabled": True, "token": "짧음"}), None)
check("토큰이 짧으면 기동 거부 사유를 준다", "토큰" in (gw3.diagnose()["reason"] or ""))

print("=== ⑥ 방화벽 판정 — 모르면 모른다고 한다 ===")
fw = _firewall_state(8138)
check("state 는 세 값 중 하나", fw["state"] in ("allowed", "blocked", "unknown"), fw["state"])
check("**판정에 사유가 따라붙는다**(상태만 주면 무엇을 고칠지 알 수 없다)", bool(fw["detail"]))
check("어느 실행 파일을 봤는지 밝힌다(venv 와 시스템 python 은 다른 프로그램이다)",
      fw.get("program", "").endswith(".exe") or os.name != "nt", fw.get("program"))
gwsrc = io.open("main/mobile/mobile_gateway.py", encoding="utf-8").read()
check("규칙이 하나도 없으면 '모름' 이 아니라 '막힘' 이다(Windows 기본값이 차단)",
      "Windows 기본값은 차단이라" in gwsrc)
check("**프로그램으로 먼저 거른다**(전체 규칙을 훑으면 8초가 넘어 타임아웃이었다)",
      "Get-NetFirewallApplicationFilter -Program $e" in gwsrc)

print("=== ⑦ 배선 — 네 곳 ===")
srcs = {
    "app.register": app_source(),
    "JsApi": io.open("main/gui/webview_gui.py", encoding="utf-8").read(),
    "_WS_RETURN": io.open("main/gui/ws_gui.py", encoding="utf-8").read(),
    "preload": io.open("electron_poc/preload.js", encoding="utf-8").read(),
}
for name in ("mobile_status", "mobile_pair_qr"):
    check("%s — 네 곳 전부" % name,
          ('register_callback("%s"' % name) in srcs["app.register"]
          and ("def %s(" % name) in srcs["JsApi"]
          and ('"%s"' % name) in srcs["_WS_RETURN"]
          and ("'%s'" % name) in srcs["preload"])

check("**게이트웨이가 못 떠도 객체를 버리지 않는다**(진단이 가장 필요한 순간이다)",
      "self.mobile_gateway = gw" in srcs["app.register"]
      and "gw if gw.start() else None" not in srcs["app.register"])

print("=== ⑧ 화면 ===")
html = io.open("main/static/index.html", encoding="utf-8").read()
js = io.open("main/static/js/tabs/settings_tab.js", encoding="utf-8").read()
check("설정 탭에 '폰 연결' 카드가 있다", 'data-acc="acc-phone"' in html)
check("**펼칠 때만 조회한다**(방화벽 조회가 1초라 탭 여는 게 느려진다)",
      "aria-expanded') === 'true') loadPhone()" in js)
check("QR 은 눌러야 뜬다(설정 탭을 연 채 화면을 공유하는 일이 있다)",
      "mob-qr-show" in html and "showPairQr" in js)
check("QR 이 토큰을 담는다는 사실을 화면이 말한다", "토큰을 담고 있으니" in html)
check("정오 판정을 색만으로 말하지 않는다(기호를 함께 붙인다)", "mob-mark" in js and ".mob-mark" in css)

print("=== ⑨ 폰 앱 — 딥링크로 받는다(카메라 코드 없이) ===")
APP = "C:/vscode_prj/MIVIS/Android_app"
if not os.path.isdir(APP):
    print("  (건너뜀 — 폰 앱 저장소가 이 기계에 없음)")
else:
    man = io.open(APP + "/app/src/main/AndroidManifest.xml", encoding="utf-8").read()
    act = io.open(APP + "/app/src/main/java/dev/mivis/app/MainActivity.kt", encoding="utf-8").read()
    setup = io.open(APP + "/app/src/main/java/dev/mivis/app/ui/SetupScreen.kt", encoding="utf-8").read()
    check("매니페스트가 mivis://pair 를 받는다",
          'android:scheme="mivis"' in man and 'android:host="pair"' in man)
    check("**앱에 카메라·ML Kit 이 없다**(스캔은 폰 기본 카메라가 이미 할 줄 안다)",
          "mlkit" not in man.lower() and "android.permission.CAMERA" not in man)
    check("앱이 이미 떠 있어도 받는다(onNewIntent)", "readPairIntent(intent)" in act)
    check("**스캔만으로 저장되지 않는다**(누가 만든 QR 인지 알 수 없다)",
          "pairSeed" in act and "seedUrl" in setup)
    check("아직 저장 전이라고 화면이 말한다", "아직 저장되지 않았습니다" in setup)

print()
print("결과: " + ("전부 통과" if ok else "*** 실패 있음 ***"))
sys.exit(0 if ok else 1)
