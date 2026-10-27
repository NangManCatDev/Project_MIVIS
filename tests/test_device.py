# -*- coding: utf-8 -*-
"""기기 조작 — 배터리·밝기·시스템 음량·Wi-Fi·블루투스·전원(electron_poc/device_control.js · main/static/js/panels/device_panel.js).

지키는 것:
  · 덱(화면이 도는 기계)의 것이라 Electron 메인에 있다. 사람이 누르는 것 — AI 도구가 아니다.
  · 전원은 확인 상자를 거친 것만(confirm:true). device_control 도 confirm 없으면 아무것도 실행하지 않는다.
  · 없는 것·바꿀 수 없는 것은 그렇다고 말한다(윈도우 블루투스 연결 등) — 되는 척하지 않는다.
  · 사람이 넣는 값(SSID·비밀번호·장치 주소)은 인자 배열로만 — 셸 문자열에 끼우지 않는다. 장치 주소는 형식 검사.
  · 윈도우 netsh 는 지역화된다 — 'SSID' 와 '%' 로 읽는다(한국어·영어 둘 다).
  · 밝기 0% 는 화면이 꺼진다 — 1% 로.
(이 PC 에서 실제로: 상태 읽기, 음량 바꿨다가 되돌리기, 전원은 확인 없이 거절. Electron 화면: 덱처럼 꾸민 가짜 상태로
 Wi-Fi 찾기·비밀번호·연결·블루투스 찾기, 전원은 확인 상자까지만. 리눅스 길은 아래 출력 표본으로만 — 실기기 미확인.)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:220]) if extra else ""))
    if not cond:
        ok = False


read = lambda p: open(p, encoding="utf-8").read()
dc, mainjs, pre = read("electron_poc/device_control.js"), read("electron_poc/main.js"), read("electron_poc/preload.js")
panel, bp, bpcss, html = (read("main/static/js/panels/device_panel.js"), read("main/static/js/core/bigpicture.js"),
                          read("main/static/css/bigpicture.css"), read("main/static/index.html"))
tools, remote = read("main/llm/agent_tools.py"), read("main/static/js/core/ui_remote.js")

print("=== 붙이기 ===")
for m in ("device_status", "device_command"):
    check("preload IPC + main.js 핸들러: " + m, "'%s'" % m in pre and "ipcMain.handle('api:%s'" % m in mainjs)
check("윈도우 음량 DLL 은 앱 상태 폴더에 한 번(DEVICE_OPTS)", "const DEVICE_OPTS = { dllDir: APP_STATE_DIR };" in mainjs)
check("AI 도구에 기기 조작이 없다(전원 끄기를 AI 가 하면 안 된다)", "device_command" not in tools and "device_status" not in tools)
check("설정 → 기기 칸 + AI 리모컨은 열어 보이기만", 'data-acc="acc-device"' in html and 'id="set-device-panel"' in html
      and "'기기': '기기'" in remote)
check("device_panel.js 는 files_tab.js 뒤(확인 상자·알림을 쓴다)",
      html.index('<script src="js/tabs/files_tab.js"></script>') < html.index('<script src="js/panels/device_panel.js"></script>'))
check("빅픽처 빠른 메뉴 맨 아래에 기기 패널(전원이 끝에)", "window.MivisDevice.mount($('bp-device'))" in bp
      and bp.index("bc.id = 'bp-broadcast';") < bp.index("dv.id = 'bp-device';"))
check("위 막대 배터리 %는 배터리가 있을 때만", "w.hidden = !(b && b.present);" in bp and ".bp-quick .i[hidden] { display: none; }" in bpcss)

print("=== 화면 ===")
check("전원은 확인 상자를 거친 것만", re.search(r"MivisConfirm\(p\.title, p\.text, p\.ok, p\.danger\)[\s\S]{0,400}cmd\('power', \{ action: action, confirm: true \}\)", panel) is not None)
check("다시 시작·끄기는 위험 표시", "restart: { title: '기기를 다시 시작할까요?'" in panel and "danger: true" in panel)
check("'끄기'가 셋이면 잘못 누른다 — 대상을 붙인 라벨", "'Wi-Fi 끄기'" in panel and "'블루투스 끄기'" in panel and "'전원 끄기'" in panel
      and not re.search(r"btn\('끄기'", panel))
check("Wi-Fi 비밀번호는 password 칸, 한글 조합 중 Enter/Esc 는 가로채지 않는다",
      "i.type = 'password';" in panel and "if (e.isComposing || e.keyCode === 229) return;" in panel)
check("슬라이더는 놓을 때 한 번만 보낸다(PowerShell 이 줄을 서지 않게)", "r.addEventListener('change', function () { onDone(Number(r.value)); });" in panel)
check("없는 것은 사유를 보인다", "hint(box, (st.brightness && st.brightness.reason)" in panel and "hint(box, w.reason ||" in panel)
check("장치 이름·SSID 는 textContent 로", not re.search(r"innerHTML\s*=\s*[^;]*(\.name|\.ssid)", panel))

print("=== device_control.js (Node 로 — 파싱·명령 짜기만, 아무것도 실행하지 않음) ===")


def node_cmd():
    n = shutil.which("node")
    if n:
        return [n], {}
    exe = os.path.join("electron_poc", "node_modules", "electron", "dist", "electron.exe" if os.name == "nt" else "electron")
    if os.path.exists(exe):
        return [exe], {"ELECTRON_RUN_AS_NODE": "1"}
    return None, None


SAMPLES = {
    "netsh_if_ko": "시스템에 1 인터페이스가 있습니다.\n\n    이름                   : Wi-Fi\n    설명                   : Intel(R) Wi-Fi 6 AX201\n"
                   "    물리적 주소            : aa:bb:cc:dd:ee:ff\n    상태                   : 연결됨\n    SSID                   : 우리집 5G\n"
                   "    BSSID                  : 11:22:33:44:55:66\n    인증                   : WPA2-개인\n    신호                   : 90%\n",
    "netsh_if_en": "There is 1 interface on the system:\n\n    Name                   : Wi-Fi\n    State                  : connected\n"
                   "    SSID                   : MyHome\n    BSSID                  : 11:22:33:44:55:66\n    Signal                 : 88%\n",
    "netsh_if_off": "There is 1 interface on the system:\n\n    Name                   : Wi-Fi\n    State                  : disconnected\n",
    "netsh_nets_ko": "인터페이스 이름 : Wi-Fi\n현재 4개의 네트워크를 볼 수 있습니다.\n\nSSID 1 : 우리집 5G\n    네트워크 종류            : 인프라\n"
                     "    인증                    : WPA2-개인\n    암호화                  : CCMP\n    BSSID 1                 : 11:22:33:44:55:66\n"
                     "         신호             : 88%\n\nSSID 2 : Free WiFi\n    네트워크 종류            : 인프라\n    인증                    : 개방\n"
                     "    암호화                  : 없음\n         신호             : 31%\n\nSSID 3 : \n    인증                    : WPA2-개인\n"
                     "         신호             : 40%\n",
    "netsh_nets_en": "SSID 1 : Cafe\n    Network type            : Infrastructure\n    Authentication          : WPA3-Personal\n"
                     "         Signal             : 64%\nSSID 2 : Lobby\n    Authentication          : Open\n         Signal             : 20%\n",
    "nmcli": "*:MyHome:82:WPA2\n :MyHome:60:WPA2\n :카페\\:5G:64:WPA2 WPA3\n :Free WiFi:31:--\n ::20:WPA2\n",
    "bt": "Device AA:BB:CC:DD:EE:01 WH-1000XM5\nDevice aa:bb:cc:dd:ee:02 MX Keys Mini\nController 00:11:22:33:44:55 deck\n",
    "btshow": "Controller 00:1A:7D:DA:71:13 (public)\n\tName: deck\n\tPowered: yes\n",
}
JS = r"""
const d = require(process.argv[2]);
const S = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
const P = d.parse, out = {};
out.ifKo = P.netshInterface(S.netsh_if_ko); out.ifEn = P.netshInterface(S.netsh_if_en); out.ifOff = P.netshInterface(S.netsh_if_off);
out.netsKo = P.netshNetworks(S.netsh_nets_ko); out.netsEn = P.netshNetworks(S.netsh_nets_en);
out.nmcli = P.nmcliWifi(S.nmcli); out.bt = P.btDevices(S.bt); out.btShow = P.btShow(S.btshow); out.btShowNone = P.btShow('');
out.wp1 = P.wpctl('Volume: 0.45 [MUTED]'); out.wp2 = P.wpctl('Volume: 1.00'); out.wpBad = P.wpctl('');
out.pa = P.pactl('Volume: front-left: 42598 /  65% / -11.23 dB,   front-right: 42598 /  65% / -11.23 dB', 'Mute: no');
out.am = P.amixer('  Front Left: Playback 52428 [80%] [-5.00dB] [on]'); out.amOff = P.amixer('Mono: Playback 0 [0%] [-inf] [off]');
out.br = P.brightnessctl('intel_backlight,backlight,12000,63%,19200');
const L = d.planLinux, W = d.planWin;
out.lBright0 = L('brightness', { value: 0 }); out.lVol = L('volume', { value: 150 }); out.lMute = L('mute', { on: true });
out.lWifi = L('wifi_connect', { ssid: 'My; rm -rf /', password: 'p w"d' }); out.lWifiNone = L('wifi_connect', {});
out.lBt = L('bt_connect', { id: 'aa:bb:cc:dd:ee:ff' }); out.lBtBad = L('bt_connect', { id: 'AA:BB; reboot' });
out.lPow = ['sleep', 'restart', 'shutdown', 'nope'].map((a) => L('power', { action: a }));
out.wPow = ['sleep', 'restart', 'shutdown', 'nope'].map((a) => W('power', { action: a }));
out.wVol = W('volume', { value: 50 }).ps.slice(-40); out.wBt = W('bt_connect', { id: 'AA:BB:CC:DD:EE:FF' });
out.xml = d.wifiProfileXml('A&B<"집', 'p&w<');
out.xmlOpen = d.wifiProfileXml('Lobby', '');
(async () => {
  out.powNoConfirm = await d.command('power', { action: 'shutdown' });
  out.powBadAction = await d.command('power', { action: 'nope', confirm: true });
  out.btBadId = await d.command('bt_connect', { id: 'not-a-mac' });
  out.unknown = await d.command('format_disk', {});
  process.stdout.write(JSON.stringify(out));
})();
"""
cmd, env = node_cmd()
if not cmd:
    print("  SKIP Node/Electron 이 없어 device_control.js 시험을 건너뜀")
else:
    tmp = tempfile.mkdtemp(prefix="mivis-dev-test-")
    js, sp = os.path.join(tmp, "t.js"), os.path.join(tmp, "s.json")
    open(js, "w", encoding="utf-8").write(JS)
    open(sp, "w", encoding="utf-8").write(json.dumps(SAMPLES, ensure_ascii=False))
    try:
        p = subprocess.run(cmd + [js, os.path.abspath("electron_poc/device_control.js"), sp], capture_output=True,
                           text=True, encoding="utf-8", env=dict(os.environ, **env), timeout=60)
        r = json.loads(p.stdout or "{}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not r:
        check("Node 실행", False, p.stderr[-300:])
    else:
        check("netsh(한국어) 연결: SSID·신호", r["ifKo"] == {"connected": True, "ssid": "우리집 5G", "signal": 90}, r["ifKo"])
        check("netsh(영어) 연결", r["ifEn"] == {"connected": True, "ssid": "MyHome", "signal": 88}, r["ifEn"])
        check("netsh 끊김(SSID 줄 없음)", r["ifOff"]["connected"] is False)
        check("netsh(한국어) 주변: 이름·신호·잠금, 숨은 SSID 는 뺀다",
              r["netsKo"] == [{"ssid": "우리집 5G", "signal": 88, "secure": True}, {"ssid": "Free WiFi", "signal": 31, "secure": False}], r["netsKo"])
        check("netsh(영어) 주변: WPA3 잠금 · Open 열림", r["netsEn"] == [{"ssid": "Cafe", "signal": 64, "secure": True},
                                                                   {"ssid": "Lobby", "signal": 20, "secure": False}], r["netsEn"])
        check("nmcli: 연결된 것 먼저, 같은 이름은 하나, 값 안의 \\: 는 콜론, 숨은 SSID 는 뺀다",
              [(n["ssid"], n["active"], n["secure"]) for n in r["nmcli"]] == [("MyHome", True, True), ("카페:5G", False, True), ("Free WiFi", False, False)], r["nmcli"])
        check("bluetoothctl 장치(주소는 대문자, Controller 줄은 아님)",
              r["bt"] == [{"id": "AA:BB:CC:DD:EE:01", "name": "WH-1000XM5"}, {"id": "AA:BB:CC:DD:EE:02", "name": "MX Keys Mini"}], r["bt"])
        check("bluetoothctl show", r["btShow"] == {"present": True, "powered": True} and r["btShowNone"]["present"] is False)
        check("음량: wpctl · pactl · amixer", r["wp1"] == {"percent": 45, "muted": True} and r["wp2"] == {"percent": 100, "muted": False}
              and r["wpBad"] is None and r["pa"] == {"percent": 65, "muted": False} and r["am"] == {"percent": 80, "muted": False}
              and r["amOff"]["muted"] is True)
        check("brightnessctl -m", r["br"] == 63)
        check("밝기 0 → 1% (화면이 꺼지지 않게)", r["lBright0"]["args"] == ["set", "1%"])
        check("음량은 0~100 으로 묶는다(wpctl 1.00), 없으면 pactl → amixer", r["lVol"]["args"][-1] == "1.00"
              and r["lVol"]["alt"]["cmd"] == "pactl" and r["lVol"]["alt2"]["cmd"] == "amixer")
        check("SSID·비밀번호는 인자 배열로(셸 문자열 아님)", r["lWifi"]["args"] == ["dev", "wifi", "connect", "My; rm -rf /", "password", 'p w"d']
              and "ps" not in r["lWifi"] and r["lWifiNone"].get("error"))
        check("장치 주소 형식 검사", r["lBt"]["args"] == ["connect", "AA:BB:CC:DD:EE:FF"] and r["lBtBad"].get("error"))
        check("리눅스 전원: suspend · reboot · poweroff, 모르는 동작은 거절",
              [x.get("args") for x in r["lPow"][:3]] == [["suspend"], ["reboot"], ["poweroff"]] and r["lPow"][3].get("error")
              and all(x.get("power") for x in r["lPow"][:3]))
        check("윈도우 전원: 절전 · /r · /s, 모르는 동작은 거절", "SetSuspendState" in r["wPow"][0]["ps"]
              and r["wPow"][1]["args"] == ["/r", "/t", "0"] and r["wPow"][2]["args"] == ["/s", "/t", "0"] and r["wPow"][3].get("error"))
        check("윈도우 음량은 Core Audio(DLL)", "[MivisAudioV1]::Set(0.50)" in r["wVol"])
        check("윈도우 블루투스 연결은 못 한다고 말한다", "윈도우에서는" in r["wBt"].get("error", ""))
        check("Wi-Fi 프로필 XML: 이름·비밀번호 이스케이프 + SSID hex", "<name>A&amp;B&lt;&quot;집</name>" in r["xml"]
              and "<keyMaterial>p&amp;w&lt;</keyMaterial>" in r["xml"] and "<hex>" + "A&B<\"집".encode("utf-8").hex().upper() + "</hex>" in r["xml"])
        check("열린 네트워크 프로필", "<authentication>open</authentication>" in r["xmlOpen"] and "keyMaterial" not in r["xmlOpen"])
        check("확인 없는 전원은 실행 전에 거절", r["powNoConfirm"] == {"ok": False, "error": "확인 없이 전원을 바꾸지 않습니다"})
        check("모르는 전원 동작·잘못된 주소·모르는 동작은 실행 전에 거절",
              r["powBadAction"]["ok"] is False and r["btBadId"]["ok"] is False and "모르는 동작" in r["unknown"]["error"])

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
