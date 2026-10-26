// 기기 조작 — 배터리 · 화면 밝기 · 시스템 음량 · Wi-Fi · 블루투스 · 전원.
//
// 덱에는 MIVIS 만 있다. 와이파이를 바꾸거나 이어폰을 붙이거나 끄려고 OS 설정을 열 수 없다 — 그래서 여기 있다.
// 화면이 도는 기계(덱)의 것이라 Python 백엔드가 아니라 Electron 메인에 둔다(백엔드가 서버로 가도 그대로).
// 사람이 빠른 메뉴·설정에서 누르는 것이다. AI 도구가 아니다(전원 끄기를 AI 가 하면 안 된다).
//
// OS 마다 길이 다르다:
//   윈도우  PowerShell(CIM·Core Audio)·netsh. 블루투스 연결 바꾸기·와이파이 켜고 끄기는 명령줄 길이 없어 '목록만'.
//   리눅스  nmcli · bluetoothctl · brightnessctl · wpctl(없으면 pactl → amixer) · systemctl · /sys/class/power_supply.
// 없는 것은 { supported:false, reason } 로 말한다 — 지어내지 않는다.
//
// 구조: parse.* (출력 → 값)와 plan*(동작 → 명령)은 순수 함수라 테스트가 명령을 실행하지 않고 확인한다.
'use strict';
const { execFile } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const IS_WIN = process.platform === 'win32';

// ════════════════════ 실행 ════════════════════
// 출력은 바이트로 받아 푼다. netsh 같은 콘솔 도구는 OEM 코드페이지(한국어 윈도우는 949)로 내보내서
// utf8 로 읽으면 한글 SSID·'개방'·오류 글이 깨졌다(감사 실측: netsh /? 에 U+FFFD 608개).
// UTF-8 로 맞으면 그대로(PowerShell 은 OutputEncoding 을 UTF8 로 둔다), 아니면 OEM 코드페이지로.
const OEM_LABEL = { 949: 'euc-kr', 932: 'shift_jis', 936: 'gbk', 950: 'big5', 866: 'ibm866',
                    437: 'windows-1252', 850: 'windows-1252', 1252: 'windows-1252' };
let _oemDecoder = null;
function oemDecoder() {
  if (_oemDecoder) return _oemDecoder;
  let cp = 0;
  try {
    const out = require('child_process').execFileSync('cmd', ['/c', 'chcp'], { windowsHide: true, timeout: 3000 });
    cp = parseInt((/(\d+)\s*$/.exec(out.toString('latin1').trim()) || [])[1], 10) || 0;
  } catch (_) { /* 모르면 utf-8 */ }
  try { _oemDecoder = new TextDecoder(OEM_LABEL[cp] || 'utf-8'); } catch (_) { _oemDecoder = new TextDecoder('utf-8'); }
  return _oemDecoder;
}
function decodeOut(buf) {
  if (!buf || !buf.length) return '';
  try { return new TextDecoder('utf-8', { fatal: true }).decode(buf); } catch (_) { /* utf-8 아님 */ }
  return IS_WIN ? oemDecoder().decode(buf) : Buffer.from(buf).toString('utf8');
}
function run(cmd, args, timeout) {
  return new Promise((resolve) => {
    execFile(cmd, args, { timeout: timeout || 15000, windowsHide: true, maxBuffer: 4 * 1024 * 1024, encoding: 'buffer' },
      (err, stdout, stderr) => resolve({ code: err ? (typeof err.code === 'number' ? err.code : -1) : 0,
                                         stdout: decodeOut(stdout), stderr: decodeOut(stderr),
                                         missing: !!(err && err.code === 'ENOENT') }));
  });
}
// -EncodedCommand(UTF-16LE base64) — 스크립트 속 큰따옴표·줄바꿈(C# here-string)이 명령줄 인용에서 깨지지 않게.
// 실패는 스크립트 안에서 잡아 'MIVIS_ERR:사유' 한 줄로 낸다 — 그냥 두면 stderr 가 CLIXML(진행 표시·오류 개체 XML)로 와서
// 화면에 XML 이 그대로 찍힌다(실측). 진행 표시('모듈을 준비하는 중')도 끈다.
function ps(script, timeout) {
  const full = "$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.Encoding]::UTF8;" +
    'try{' + script + "}catch{[Console]::Out.WriteLine('MIVIS_ERR:'+$_.Exception.Message);exit 1}";
  return run('powershell.exe', ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand',
    Buffer.from(full, 'utf16le').toString('base64')], timeout || 20000);
}
const _has = {};
async function has(cmd) {
  if (IS_WIN) return false;
  if (_has[cmd] === undefined) _has[cmd] = (await run('sh', ['-c', 'command -v ' + cmd], 3000)).code === 0;
  return _has[cmd];
}
// PowerShell 작은따옴표 문자열. ' 만이 아니라 ’ ‘ ‚ ‛ 도 PowerShell 에겐 따옴표다 — 사용자 이름에 ’ 가 있으면
// DLL 경로가 깨져 음량 조절이 늘 실패했다. 따옴표류는 전부 두 번 써서 이스케이프한다.
function psq(s) { return "'" + String(s).replace(/['‘’‚‛]/g, '$&$&') + "'"; }

// ════════════════════ 파싱(순수) ════════════════════
const parse = {
  /** 'key : value' 줄들 → [{k, v}] (netsh 처럼 지역화된 출력도 모양은 같다) */
  kv(text) {
    const out = [];
    for (const line of String(text || '').split(/\r?\n/)) {
      const m = /^\s*([^:]+?)\s*:\s?(.*)$/.exec(line);
      if (m) out.push({ k: m[1].trim(), v: m[2].trim(), indent: /^\s*/.exec(line)[0].length });
    }
    return out;
  },
  /** netsh wlan show interfaces → {connected, ssid, signal}. 키 이름은 지역화되지만 'SSID' 와 '%' 는 그대로다. */
  netshInterface(text) {
    const kv = parse.kv(text);
    const ssid = kv.find((x) => x.k === 'SSID');
    const sig = kv.find((x) => /^\d{1,3}%$/.test(x.v));
    return { connected: !!(ssid && ssid.v), ssid: ssid ? ssid.v : '', signal: sig ? parseInt(sig.v, 10) : null };
  },
  /** netsh wlan show networks mode=bssid → [{ssid, signal, secure}] */
  netshNetworks(text) {
    const nets = [];
    let cur = null;
    for (const line of String(text || '').split(/\r?\n/)) {
      const head = /^SSID \d+\s*:\s?(.*)$/.exec(line.trim());
      if (head) { cur = { ssid: head[1].trim(), signal: null, auth: '' }; nets.push(cur); continue; }
      if (!cur) continue;
      const m = /^\s*([^:]+?)\s*:\s?(.*)$/.exec(line);
      if (!m) continue;
      const v = m[2].trim();
      if (cur.signal == null && /^\d{1,3}%$/.test(v)) cur.signal = parseInt(v, 10);
      if (!cur.auth && /WPA|WEP|Open|개방|열기|SAE|OWE/i.test(v)) cur.auth = v;
    }
    return nets.filter((n) => n.ssid).map((n) => ({ ssid: n.ssid, signal: n.signal, secure: !/^(open|개방|열기)/i.test(n.auth) }));
  },
  /** nmcli -t 출력 한 줄 → 칸들 (\: 는 값 안의 콜론) */
  nmcliFields(line) {
    const out = [];
    let cur = '';
    for (let i = 0; i < line.length; i++) {
      const c = line[i];
      if (c === '\\' && i + 1 < line.length) { cur += line[++i]; continue; }
      if (c === ':') { out.push(cur); cur = ''; continue; }
      cur += c;
    }
    out.push(cur);
    return out;
  },
  /** nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list → [{ssid, signal, secure, active}] (같은 SSID 는 센 것 하나) */
  nmcliWifi(text) {
    const best = new Map();
    for (const line of String(text || '').split(/\r?\n/)) {
      if (!line.trim()) continue;
      const [inUse, ssid, signal, security] = parse.nmcliFields(line);
      if (!ssid) continue;
      const n = { ssid, signal: parseInt(signal, 10) || 0, secure: !!(security && security !== '--'), active: inUse === '*' };
      const prev = best.get(ssid);
      if (!prev || n.active || (!prev.active && n.signal > prev.signal)) best.set(ssid, n);
    }
    return [...best.values()].sort((a, b) => (b.active - a.active) || (b.signal - a.signal));
  },
  /** bluetoothctl devices [Paired|Connected] → [{id, name}] */
  btDevices(text) {
    const out = [];
    for (const line of String(text || '').split(/\r?\n/)) {
      const m = /^Device\s+([0-9A-F]{2}(?::[0-9A-F]{2}){5})\s+(.*)$/i.exec(line.trim());
      if (m) out.push({ id: m[1].toUpperCase(), name: m[2].trim() || m[1] });
    }
    return out;
  },
  /** bluetoothctl show → {present, powered} */
  btShow(text) {
    const t = String(text || '');
    return { present: /Controller\s+[0-9A-F:]{17}/i.test(t), powered: /Powered:\s*yes/i.test(t) };
  },
  /** wpctl get-volume → {percent, muted} */
  wpctl(text) {
    const m = /Volume:\s*([0-9.]+)/.exec(String(text || ''));
    return m ? { percent: Math.round(parseFloat(m[1]) * 100), muted: /\[MUTED\]/.test(text) } : null;
  },
  /** pactl get-sink-volume + get-sink-mute → {percent, muted} */
  pactl(volText, muteText) {
    const m = /(\d{1,3})%/.exec(String(volText || ''));
    return m ? { percent: parseInt(m[1], 10), muted: /Mute:\s*yes/i.test(String(muteText || '')) } : null;
  },
  /** amixer get Master → {percent, muted} */
  amixer(text) {
    const m = /\[(\d{1,3})%\](?:.*?\[(on|off)\])?/.exec(String(text || ''));
    return m ? { percent: parseInt(m[1], 10), muted: m[2] === 'off' } : null;
  },
  /** brightnessctl -m → percent  (예: intel_backlight,backlight,12000,63%,19200) */
  brightnessctl(text) {
    const m = /,(\d{1,3})%,/.exec(String(text || ''));
    return m ? parseInt(m[1], 10) : null;
  },
};

// ════════════════════ 명령 짜기(순수) ════════════════════
// 사람이 넣는 값(SSID·비밀번호·장치 주소)은 인자 배열로만 넘긴다 — 셸 문자열에 끼우지 않는다.
const MAC = /^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$/i;
function pct(v) { const n = Math.round(Number(v)); return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : null; }

function planLinux(action, a) {
  a = a || {};
  switch (action) {
    case 'brightness': { const v = pct(a.value); if (v == null) return { error: '밝기는 0~100' };
      return { cmd: 'brightnessctl', args: ['set', Math.max(1, v) + '%'] }; }               // 0% 는 화면이 꺼진다 — 1 로
    case 'volume': { const v = pct(a.value); if (v == null) return { error: '음량은 0~100' };
      return { cmd: 'wpctl', args: ['set-volume', '@DEFAULT_AUDIO_SINK@', (v / 100).toFixed(2)],
               alt: { cmd: 'pactl', args: ['set-sink-volume', '@DEFAULT_SINK@', v + '%'] },
               alt2: { cmd: 'amixer', args: ['set', 'Master', v + '%'] } }; }
    case 'mute': { const on = !!a.on;
      return { cmd: 'wpctl', args: ['set-mute', '@DEFAULT_AUDIO_SINK@', on ? '1' : '0'],
               alt: { cmd: 'pactl', args: ['set-sink-mute', '@DEFAULT_SINK@', on ? '1' : '0'] },
               alt2: { cmd: 'amixer', args: ['set', 'Master', on ? 'mute' : 'unmute'] } }; }
    case 'wifi_scan': return { cmd: 'nmcli', args: ['-t', '-f', 'IN-USE,SSID,SIGNAL,SECURITY', 'dev', 'wifi', 'list', '--rescan', 'yes'], timeout: 30000 };
    case 'wifi_connect': {
      const ssid = String(a.ssid || '');
      if (!ssid || ssid.length > 64) return { error: '네트워크 이름이 없습니다' };
      const args = ['dev', 'wifi', 'connect', ssid];
      if (a.password) args.push('password', String(a.password));
      return { cmd: 'nmcli', args, timeout: 45000, secret: !!a.password };
    }
    case 'wifi_disconnect': return { cmd: 'nmcli', args: ['dev', 'disconnect', String(a.iface || '')], needIface: true };
    case 'wifi_radio': return { cmd: 'nmcli', args: ['radio', 'wifi', a.on ? 'on' : 'off'] };
    case 'bt_power': return { cmd: 'bluetoothctl', args: ['power', a.on ? 'on' : 'off'] };
    case 'bt_connect': case 'bt_disconnect': case 'bt_pair': case 'bt_remove': {
      if (!MAC.test(String(a.id || ''))) return { error: '장치 주소가 올바르지 않습니다' };
      const verb = { bt_connect: 'connect', bt_disconnect: 'disconnect', bt_pair: 'pair', bt_remove: 'remove' }[action];
      return { cmd: 'bluetoothctl', args: [verb, String(a.id).toUpperCase()], timeout: 30000 };
    }
    case 'bt_scan': return { cmd: 'bluetoothctl', args: ['--timeout', '8', 'scan', 'on'], timeout: 15000 };
    case 'power': {
      const verb = { sleep: 'suspend', restart: 'reboot', shutdown: 'poweroff' }[a.action];
      if (!verb) return { error: '모르는 전원 동작' };
      return { cmd: 'systemctl', args: [verb], power: true };
    }
    default: return { error: '모르는 동작: ' + action };
  }
}

// 윈도우 Core Audio(기본 출력 장치) — C# 을 한 번 DLL 로 빌드해 두고 불러 쓴다(매번 컴파일하면 1초+).
const WIN_AUDIO_CS = [
  'using System; using System.Runtime.InteropServices;',
  '[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]',
  'interface IAudioEndpointVolume { int f1(); int f2(); int f3(); int f4();',
  ' int SetMasterVolumeLevelScalar(float fLevel, Guid ctx); int f6(); int GetMasterVolumeLevelScalar(out float pfLevel);',
  ' int f8(); int f9(); int f10(); int f11(); int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid ctx); int GetMute(out bool pbMute); }',
  '[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]',
  'interface IMMDevice { int Activate(ref Guid id, int clsCtx, int p, out IAudioEndpointVolume aev); }',
  '[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]',
  'interface IMMDeviceEnumerator { int f1(); int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ep); }',
  '[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorCom { }',
  'public class MivisAudioV1 {',
  ' static IAudioEndpointVolume V() { var e = new MMDeviceEnumeratorCom() as IMMDeviceEnumerator; IMMDevice d;',
  '  Marshal.ThrowExceptionForHR(e.GetDefaultAudioEndpoint(0, 1, out d)); IAudioEndpointVolume v; var g = typeof(IAudioEndpointVolume).GUID;',
  '  Marshal.ThrowExceptionForHR(d.Activate(ref g, 23, 0, out v)); return v; }',
  ' public static float Get() { float x; Marshal.ThrowExceptionForHR(V().GetMasterVolumeLevelScalar(out x)); return x; }',
  ' public static void Set(float x) { Marshal.ThrowExceptionForHR(V().SetMasterVolumeLevelScalar(x, Guid.Empty)); }',
  ' public static bool Muted() { bool m; Marshal.ThrowExceptionForHR(V().GetMute(out m)); return m; }',
  ' public static void Mute(bool m) { Marshal.ThrowExceptionForHR(V().SetMute(m, Guid.Empty)); }',
  '}'].join('\n');
function winAudioLoader(dllDir) {
  const dll = path.join(dllDir || os.tmpdir(), 'mivis_audio_v1.dll');
  return '$cs=@"\n' + WIN_AUDIO_CS + '\n"@;$dll=' + psq(dll) + ';' +
    'if(-not ([System.Management.Automation.PSTypeName]"MivisAudioV1").Type){' +
    'if(-not (Test-Path $dll)){Add-Type -TypeDefinition $cs -OutputAssembly $dll -OutputType Library};Add-Type -Path $dll};';
}

/** 와이파이 프로필 XML(netsh wlan add profile) — 새 네트워크에 비밀번호로 붙을 때만. 파일은 붙인 뒤 지운다. */
function wifiProfileXml(ssid, password) {
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const hex = Buffer.from(String(ssid), 'utf8').toString('hex').toUpperCase();
  const sec = password
    ? '<authEncryption><authentication>WPA2PSK</authentication><encryption>AES</encryption><useOneX>false</useOneX></authEncryption>' +
      '<sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>' + esc(password) + '</keyMaterial></sharedKey>'
    : '<authEncryption><authentication>open</authentication><encryption>none</encryption><useOneX>false</useOneX></authEncryption>';
  return '<?xml version="1.0"?><WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">' +
    '<name>' + esc(ssid) + '</name><SSIDConfig><SSID><hex>' + hex + '</hex><name>' + esc(ssid) + '</name></SSID></SSIDConfig>' +
    '<connectionType>ESS</connectionType><connectionMode>auto</connectionMode><MSM><security>' + sec + '</security></MSM></WLANProfile>';
}

function planWin(action, a, opts) {
  a = a || {};
  const dllDir = (opts && opts.dllDir) || os.tmpdir();
  switch (action) {
    case 'brightness': { const v = pct(a.value); if (v == null) return { error: '밝기는 0~100' };
      return { ps: '(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop | Select-Object -First 1 | ' +
                   'Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{Timeout=1;Brightness=' + Math.max(1, v) + '}) | Out-Null' }; }
    case 'volume': { const v = pct(a.value); if (v == null) return { error: '음량은 0~100' };
      return { ps: winAudioLoader(dllDir) + '[MivisAudioV1]::Set(' + (v / 100).toFixed(2) + ')' }; }
    case 'mute': return { ps: winAudioLoader(dllDir) + '[MivisAudioV1]::Mute($' + (a.on ? 'true' : 'false') + ')' };
    case 'wifi_scan': return { cmd: 'netsh', args: ['wlan', 'show', 'networks', 'mode=bssid'] };
    case 'wifi_connect': {
      const ssid = String(a.ssid || '');
      if (!ssid || ssid.length > 64) return { error: '네트워크 이름이 없습니다' };
      return { winConnect: true, ssid, password: a.password ? String(a.password) : '', secret: !!a.password };
    }
    case 'wifi_disconnect': return { cmd: 'netsh', args: ['wlan', 'disconnect'] };
    case 'power': {
      if (a.action === 'sleep') return { ps: 'Add-Type -AssemblyName System.Windows.Forms;[void][System.Windows.Forms.Application]::SetSuspendState("Suspend",$false,$false)', power: true };
      if (a.action === 'restart') return { cmd: 'shutdown.exe', args: ['/r', '/t', '0'], power: true };
      if (a.action === 'shutdown') return { cmd: 'shutdown.exe', args: ['/s', '/t', '0'], power: true };
      return { error: '모르는 전원 동작' };
    }
    case 'wifi_radio': return { error: '윈도우에서는 MIVIS 가 와이파이를 켜고 끌 수 없습니다' };
    case 'bt_power': case 'bt_connect': case 'bt_disconnect': case 'bt_pair': case 'bt_remove': case 'bt_scan':
      return { error: '윈도우에서는 MIVIS 가 블루투스 연결을 바꿀 수 없습니다(목록만 보입니다)' };
    default: return { error: '모르는 동작: ' + action };
  }
}

// ════════════════════ 상태 ════════════════════
async function statusWin(opts) {
  const script = [
    '$o=@{}',
    'try{$b=Get-CimInstance Win32_Battery -ErrorAction Stop|Select-Object -First 1;if($b){$o.battery=@{present=$true;percent=[int]$b.EstimatedChargeRemaining;status=[int]$b.BatteryStatus;minutes=[int]$b.EstimatedRunTime}}else{$o.battery=@{present=$false}}}catch{$o.battery=@{present=$false}}',
    'try{$br=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop|Select-Object -First 1;$o.brightness=@{supported=$true;percent=[int]$br.CurrentBrightness}}catch{$o.brightness=@{supported=$false}}',
    'try{' + winAudioLoader(opts && opts.dllDir) + '$o.volume=@{supported=$true;percent=[int][math]::Round([MivisAudioV1]::Get()*100);muted=[MivisAudioV1]::Muted()}}catch{$o.volume=@{supported=$false;reason=$_.Exception.Message}}',
    '$w=Get-Service wlansvc -ErrorAction SilentlyContinue;if($w -and $w.Status -eq "Running"){$o.wifiRaw=(netsh wlan show interfaces|Out-String)}else{$o.wifiRaw=$null}',
    '$o.bt=@(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue|Where-Object{$_.InstanceId -match "^(BTHENUM|BTHLE)\\\\DEV_"}|ForEach-Object{@{name=$_.FriendlyName;id=$_.InstanceId;ok=($_.Status -eq "OK")}})',
    '$o.btRadio=@(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue|Where-Object{$_.InstanceId -match "^(USB|PCI)\\\\"}).Count',
    '$o|ConvertTo-Json -Depth 5 -Compress'].join(';');
  const r = await ps(script, 25000);
  let o = {};
  try { o = JSON.parse(r.stdout.trim() || '{}'); } catch (_) { return { ok: false, error: '기기 상태를 읽지 못했습니다' }; }
  const bat = o.battery || {};
  // Win32_Battery.BatteryStatus: 2=전원 연결(충전 중이거나 가득), 6~9=충전 중
  const charging = [2, 6, 7, 8, 9].indexOf(bat.status) >= 0;
  const wifi = o.wifiRaw == null ? { supported: false, reason: '이 기기에는 Wi-Fi 가 없거나 꺼져 있습니다' }
                                 : Object.assign({ supported: true, canToggle: false }, parse.netshInterface(o.wifiRaw));
  const bt = Array.isArray(o.bt) ? o.bt : (o.bt ? [o.bt] : []);
  // 한 장치가 BTHENUM·BTHLE 로 여러 번 나온다 — 이름으로 하나만.
  const seen = new Set(), devices = [];
  for (const d of bt) { if (d && d.name && !seen.has(d.name)) { seen.add(d.name); devices.push({ id: '', name: d.name, paired: true, connected: null }); } }
  return {
    ok: true, platform: 'win32',
    battery: bat.present ? { present: true, percent: bat.percent, charging, minutes: bat.minutes > 0 && bat.minutes < 71582788 ? bat.minutes : null }
                         : { present: false },
    brightness: o.brightness && o.brightness.supported ? { supported: true, percent: o.brightness.percent }
                                                       : { supported: false, reason: '이 화면은 밝기 조절을 지원하지 않습니다(외장 모니터는 모니터 버튼으로)' },
    volume: o.volume && o.volume.supported ? { supported: true, percent: o.volume.percent, muted: !!o.volume.muted }
                                           : { supported: false, reason: '출력 장치를 찾지 못했습니다' },
    wifi,
    bluetooth: (o.btRadio > 0 || devices.length)
      ? { supported: true, canControl: false, powered: null, devices, reason: '윈도우에서는 MIVIS 가 블루투스 연결을 바꿀 수 없습니다(목록만)' }
      : { supported: false, reason: '이 기기에는 블루투스가 없습니다' },
    power: { actions: ['sleep', 'restart', 'shutdown'] },
  };
}

function readFirst(p) { try { return fs.readFileSync(p, 'utf8').trim(); } catch (_) { return null; } }

async function statusLinux() {
  // 배터리 — /sys/class/power_supply/BAT*
  let battery = { present: false };
  try {
    const bats = fs.readdirSync('/sys/class/power_supply').filter((n) => /^BAT/i.test(n));
    if (bats.length) {
      const b = '/sys/class/power_supply/' + bats[0];
      const st = readFirst(b + '/status') || '';
      battery = { present: true, percent: parseInt(readFirst(b + '/capacity'), 10), charging: /Charging|Full/i.test(st), minutes: null };
    }
  } catch (_) { /* 전원 연결 기기 */ }

  const [brC, vol, wifiList, wifiRadio, btShow] = await Promise.all([
    (async () => (await has('brightnessctl')) ? run('brightnessctl', ['-m']) : null)(),
    (async () => {
      if (await has('wpctl')) { const r = await run('wpctl', ['get-volume', '@DEFAULT_AUDIO_SINK@']); const p = parse.wpctl(r.stdout); if (p) return p; }
      if (await has('pactl')) { const v = await run('pactl', ['get-sink-volume', '@DEFAULT_SINK@']); const m = await run('pactl', ['get-sink-mute', '@DEFAULT_SINK@']); const p = parse.pactl(v.stdout, m.stdout); if (p) return p; }
      if (await has('amixer')) { const r = await run('amixer', ['get', 'Master']); const p = parse.amixer(r.stdout); if (p) return p; }
      return null;
    })(),
    (async () => (await has('nmcli')) ? run('nmcli', ['-t', '-f', 'IN-USE,SSID,SIGNAL,SECURITY', 'dev', 'wifi', 'list', '--rescan', 'no']) : null)(),
    (async () => (await has('nmcli')) ? run('nmcli', ['radio', 'wifi']) : null)(),
    (async () => (await has('bluetoothctl')) ? run('bluetoothctl', ['show'], 5000) : null)(),
  ]);

  const brightPct = brC ? parse.brightnessctl(brC.stdout) : null;
  let wifi = { supported: false, reason: 'nmcli(NetworkManager)가 없습니다' };
  if (wifiRadio) {
    const enabled = /enabled/i.test(wifiRadio.stdout);
    const nets = wifiList ? parse.nmcliWifi(wifiList.stdout) : [];
    const act = nets.find((n) => n.active);
    wifi = { supported: true, canToggle: true, enabled, connected: !!act, ssid: act ? act.ssid : '', signal: act ? act.signal : null };
  }
  let bluetooth = { supported: false, reason: 'bluetoothctl(BlueZ)이 없습니다' };
  if (btShow) {
    const s = parse.btShow(btShow.stdout);
    if (!s.present) bluetooth = { supported: false, reason: '블루투스 장치가 없습니다' };
    else {
      const paired = parse.btDevices((await run('bluetoothctl', ['devices', 'Paired'], 5000)).stdout);
      const conn = new Set(parse.btDevices((await run('bluetoothctl', ['devices', 'Connected'], 5000)).stdout).map((d) => d.id));
      bluetooth = { supported: true, canControl: true, powered: s.powered,
                    devices: paired.map((d) => ({ id: d.id, name: d.name, paired: true, connected: conn.has(d.id) })) };
    }
  }
  return {
    ok: true, platform: 'linux', battery,
    brightness: brightPct != null ? { supported: true, percent: brightPct } : { supported: false, reason: '밝기를 바꿀 길이 없습니다(brightnessctl 설치)' },
    volume: vol ? { supported: true, percent: vol.percent, muted: vol.muted } : { supported: false, reason: '음량을 바꿀 길이 없습니다(wpctl·pactl·amixer 없음)' },
    wifi, bluetooth, power: { actions: ['sleep', 'restart', 'shutdown'] },
  };
}

async function status(opts) {
  try {
    if (IS_WIN) return await statusWin(opts);
    if (process.platform === 'linux') return await statusLinux();
    return { ok: false, error: '이 OS 는 아직 지원하지 않습니다: ' + process.platform };
  } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
}

// ════════════════════ 동작 ════════════════════
function firstLine(r) {
  const out = String(r.stdout || '');
  const m = /MIVIS_ERR:(.*)/.exec(out);
  if (m) {
    const why = m[1].trim();
    return /지원하지 않음|not supported/i.test(why) ? '이 기기는 지원하지 않습니다' : why.slice(0, 200);
  }
  let err = String(r.stderr || '').trim();
  if (/^#< CLIXML/.test(err)) {                       // 그래도 CLIXML 이 오면 오류 글만 뽑는다
    err = (err.match(/<S S="Error">([^<]*)<\/S>/g) || []).map((s) => s.replace(/<[^>]+>/g, '').replace(/_x000D__x000A_/g, ' ')).join(' ').trim();
  }
  return (err || out.trim()).split(/\r?\n/).filter(Boolean).pop() || '';
}

async function runPlan(p) {
  let r;
  if (p.ps) r = await ps(p.ps, p.timeout);
  else r = await run(p.cmd, p.args, p.timeout);
  if (r.missing && p.alt) { r = await run(p.alt.cmd, p.alt.args, p.timeout); if (r.missing && p.alt2) r = await run(p.alt2.cmd, p.alt2.args, p.timeout); }
  return r;
}

async function wifiConnectWin(p) {
  // 이미 저장된 프로필이 있으면 그것으로, 아니면 비밀번호로 프로필을 만들어 붙고 XML 은 바로 지운다.
  let r = await run('netsh', ['wlan', 'connect', 'name=' + p.ssid], 20000);
  // 저장된 프로필로 붙었으면 끝 — 화면은 잠긴 네트워크면 늘 비밀번호를 묻는데, 여기서 그 비밀번호로
  // 프로필을 다시 만들면 오타 하나에 멀쩡한 저장 프로필이 덮이고 연결이 끊겼다(감사).
  if (r.code === 0) return r;
  const xml = path.join(os.tmpdir(), 'mivis-wlan-' + process.pid + '-' + Date.now() + '.xml');
  try {
    fs.writeFileSync(xml, wifiProfileXml(p.ssid, p.password), { encoding: 'utf8', mode: 0o600 });
    const add = await run('netsh', ['wlan', 'add', 'profile', 'filename=' + xml, 'user=current'], 15000);
    if (add.code !== 0) return add;
  } finally { try { fs.unlinkSync(xml); } catch (_) { /* noop */ } }
  return run('netsh', ['wlan', 'connect', 'name=' + p.ssid], 20000);
}

/** 동작 하나. 전원은 args.confirm === true 일 때만(화면의 확인 대화상자를 거친 것만). */
async function command(action, args, opts) {
  const a = args || {};
  if (action === 'power' && a.confirm !== true) return { ok: false, error: '확인 없이 전원을 바꾸지 않습니다' };
  const p = IS_WIN ? planWin(action, a, opts) : planLinux(action, a);
  if (p.error) return { ok: false, error: p.error };
  try {
    if (action === 'wifi_disconnect' && !IS_WIN) {
      const d = await run('nmcli', ['-t', '-f', 'DEVICE,TYPE', 'dev'], 5000);
      const dev = d.stdout.split(/\r?\n/).map(parse.nmcliFields).find((f) => f[1] === 'wifi');
      if (!dev) return { ok: false, error: 'Wi-Fi 장치를 찾지 못했습니다' };
      p.args = ['dev', 'disconnect', dev[0]];
    }
    if (action === 'wifi_scan') {
      const r = await runPlan(p);
      if (r.code !== 0) return { ok: false, error: firstLine(r) || '주변 네트워크를 찾지 못했습니다' };
      return { ok: true, networks: IS_WIN ? parse.netshNetworks(r.stdout) : parse.nmcliWifi(r.stdout) };
    }
    if (action === 'bt_scan') {
      await runPlan(p);
      const all = parse.btDevices((await run('bluetoothctl', ['devices'], 5000)).stdout);
      const paired = new Set(parse.btDevices((await run('bluetoothctl', ['devices', 'Paired'], 5000)).stdout).map((d) => d.id));
      return { ok: true, devices: all.filter((d) => !paired.has(d.id)) };
    }
    if (action === 'bt_pair' && !IS_WIN) {
      const r1 = await runPlan(p);
      if (r1.code !== 0 && !/AlreadyExists/i.test(r1.stdout + r1.stderr)) return { ok: false, error: firstLine(r1) || '페어링하지 못했습니다' };
      await run('bluetoothctl', ['trust', p.args[1]], 10000);
      const r2 = await run('bluetoothctl', ['connect', p.args[1]], 30000);
      return r2.code === 0 ? { ok: true } : { ok: true, warning: '페어링은 됐지만 연결하지 못했습니다 — ' + firstLine(r2) };
    }
    const r = p.winConnect ? await wifiConnectWin(p) : await runPlan(p);
    if (r.missing) return { ok: false, error: '이 기기에 필요한 프로그램이 없습니다(' + (p.cmd || 'powershell') + ')' };
    if (r.code !== 0) return { ok: false, error: firstLine(r) || '하지 못했습니다' };
    if (/Failed|Error|실패|오류/i.test(r.stdout) && !p.power) return { ok: false, error: firstLine(r) };
    return { ok: true };
  } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
}

module.exports = { status, command, parse, planLinux, planWin, wifiProfileXml, winAudioLoader };
