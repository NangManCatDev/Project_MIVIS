// [PoC step-2] 우리 진짜 index.html 을 Electron 에 띄우고, window.pywebview.api 를
// IPC→Node 로 제공해 파일탐색/콘솔이 실제 동작하는지 검증.
const { app, BrowserWindow, ipcMain, screen } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { execFile, spawn } = require('child_process');
const si = require('systeminformation');

// ── 앱 신원 · userData 위치 (앱 이름 JARVIS → MIVIS) ──────────────────────
// Electron 은 userData 폴더 이름을 package.json 의 name/productName 에서 만든다. 이름만
// 바꾸면 폴더가 통째로 새로 생겨 **localStorage(독 배치·핀·열린 탭·즐겨찾기)와 인앱 브라우저
// 로그인 세션(Partitions/)이 전부 사라진 것처럼** 보인다. 그래서 두 가지를 직접 한다.
//
//  1) 경로를 이름에 맡기지 않고 %APPDATA%/MIVIS/electron 으로 고정한다.
//     - dev(name)와 packaged(productName)가 서로 다른 폴더를 쓰던 문제도 같이 사라진다.
//     - 상태 DB(%APPDATA%/MIVIS/state.db, main/state_paths.py)와 한 지붕 아래 모이되,
//       Chromium 이 관리하는 파일들과는 하위 폴더로 분리한다(같은 층에 두면 위험).
//  2) 옛 폴더가 있고 새 폴더가 비어 있으면 **상태만** 한 번 옮긴다. 캐시류는 다시 만들어지므로
//     복사하지 않는다(294MB 중 ~140MB 만 이동).
const APP_STATE_DIR = path.join(app.getPath('appData'), 'MIVIS');
const USER_DATA = path.join(APP_STATE_DIR, 'electron');
// 상태가 든 항목만. 나머지(Cache·Code Cache·GPUCache·Service Worker·Dictionaries·DIPS…)는
// 재생성되므로 옮기지 않는다.
const _MIGRATE_ENTRIES = [
  'Local Storage', 'Session Storage', 'IndexedDB', 'Partitions',
  'Preferences', 'Local State', 'Network', 'second-window.json',
];
function _migrateUserData() {
  try {
    if (fs.existsSync(path.join(USER_DATA, 'Local Storage'))) return;   // 이미 옮겼다
    const legacy = ['jarvis-electron', 'jarvis-electron-poc', 'Jarvis', 'Javis']
      .map((n) => path.join(app.getPath('appData'), n))
      .find((d) => fs.existsSync(path.join(d, 'Local Storage')));
    if (!legacy) return;
    fs.mkdirSync(USER_DATA, { recursive: true });
    let moved = 0;
    for (const name of _MIGRATE_ENTRIES) {
      const src = path.join(legacy, name);
      if (!fs.existsSync(src)) continue;
      try { fs.cpSync(src, path.join(USER_DATA, name), { recursive: true }); moved++; }
      catch (e) { console.warn('[userData] 이전 실패:', name, e.message); }
    }
    // 옛 폴더는 지우지 않는다 — 이전이 잘못돼도 사용자가 되돌릴 수 있게 남긴다.
    console.log(`[userData] ${legacy} → ${USER_DATA} (${moved}개 항목 이전, 캐시 제외)`);
  } catch (e) { console.warn('[userData] 이전 건너뜀:', e.message); }
}
app.setName('MIVIS');
_migrateUserData();
app.setPath('userData', USER_DATA);

function primaryIPv4() {
  const ifs = os.networkInterfaces();
  for (const name of Object.keys(ifs)) {
    for (const a of (ifs[name] || [])) {
      if (a.family === 'IPv4' && !a.internal) return { ip: a.address, iface: name };
    }
  }
  return { ip: '127.0.0.1', iface: 'local' };
}

const PROBE = process.argv.includes('--probe');
const WINDOWED = PROBE || process.argv.includes('--windowed');   // 그 외엔 풀스크린(키오스크)

// ── 세컨드 스크린 (MIVIS_세컨드스크린_요구사항설계서.md) ──
// 기존 PyQt5 보조 UI(visualize_screen)를 대체하는 별도 BrowserWindow.
//   --no-second   : 세컨드 창을 띄우지 않음
//   --second-only : 세컨드 창만 띄움(단독 검수 — D-5 단독 실행 허용)
const NO_SECOND = PROBE || process.argv.includes('--no-second');
const SECOND_ONLY = process.argv.includes('--second-only');
// 디스플레이 인덱스: run.py 가 config.json(ui.second_display)을 읽어 환경변수로 넘긴다.
const MAIN_DISPLAY = parseInt(process.env.MIVIS_MAIN_DISPLAY || '0', 10) || 0;
const SECOND_DISPLAY = parseInt(process.env.MIVIS_SECOND_DISPLAY || '1', 10) || 1;
// 모니터가 하나뿐이면 두 창을 동시에 풀스크린으로 띄울 수 없다. run.py 가
// MIVIS_DISPLAY_MODE=single 을 넘겨주면 세컨드를 **숨긴 채** 만들고 토글로만 전환한다
// (구 PyQt 대시보드의 싱글모니터 동작을 그대로 이어받는다).
const SINGLE_MODE = (process.env.MIVIS_DISPLAY_MODE || '').trim().toLowerCase() === 'single';

// ── dev / packaged 경로 분기 ──────────────────────────────────────────────
// dev: electron_poc/ 에서 실행, REPO = 프로젝트 루트(__dirname/..). static/config 는 REPO 기준.
// packaged: electron-builder 가 main.js·preload·static 을 app(asar) 에, Python 백엔드를
//   extraResources(resources/backend/MivisBackend/) 에 동봉.
//   - STATIC: 동봉된 static (files 에 ../main/static 을 main/static 으로 넣음 → __dirname/main/static)
//   - 백엔드: resources/backend/MivisBackend/MivisBackend.exe (spawn)
//   - config.json: 백엔드 exe 폴더(backend dir)에서 backend.py 가 로드 → 그쪽 기준.
//
// 주의: app.isPackaged 는 모듈 로드 시점에 쓰지 않는다 — run.py 가 ELECTRON_RUN_AS_NODE
// 로 electron 을 띄우는 경로/일부 상황에서 require('electron') 의 app 이 undefined 라
// 'Cannot read properties of undefined' 로 죽는다. 대신 __dirname 에 app.asar 가 들어있는지로
// packaged 를 판별한다(패키징되면 main.js 는 .../resources/app.asar/ 안에서 로드됨).
const PACKAGED = __dirname.includes('app.asar') || /[\\/]resources[\\/]app([\\/]|$)/.test(__dirname);
const BACKEND_DIR = PACKAGED
  ? path.join(process.resourcesPath, 'backend', 'MivisBackend')
  : __dirname;   // dev: backend.py 가 electron_poc/ 에 있음
const REPO = PACKAGED ? BACKEND_DIR : path.resolve(__dirname, '..');
const STATIC = PACKAGED ? path.join(__dirname, 'main', 'static')
                        : path.join(REPO, 'main', 'static');
const PROJECT_ROOT = REPO;
const WS_PORT = 8137;
const FS_MAX_EDIT_BYTES = 10 * 1024 * 1024;   // 편집기로 열 수 있는 최대 파일 크기(10MB)

// ── TTS 팩(고품질 음성) 감지 ──────────────────────────────────────────────
// 팩 = backend.py 를 돌릴 수 있는 완전한 Python 환경(MivisTTS/: python/ + GPT-SoVITS +
// TTS_Models + main + backend.py). 있으면 그 python 으로 backend 를 실행해 GPT-SoVITS TTS 가
// 동작한다. 위치 우선순위: config.tts.pack_dir → 기본위치(packaged: resources/tts/MivisTTS,
// dev: REPO/dist_tts/MivisTTS). 없으면 경량 backend(pyttsx3)로 폴백.
//
// 앱 이름이 JARVIS→MIVIS 로 바뀌기 전에 받은 팩은 폴더명이 'JavisTTS' 다. 팩은 수 GB 라
// 사용자에게 다시 받게 할 수 없으므로 옛 이름도 계속 후보로 둔다(새 이름 우선).
const PACK_NAMES = ['MivisTTS', 'JavisTTS'];
function _readConfig() {
  // config.json 위치: packaged=BACKEND_DIR, dev=REPO. 둘 다 시도.
  for (const base of [BACKEND_DIR, REPO]) {
    try {
      const c = JSON.parse(fs.readFileSync(path.join(base, 'config.json'), 'utf8'));
      if (c) return c;
    } catch (e) { /* 다음 후보 */ }
  }
  return {};
}
function findTtsPack() {
  const cfg = _readConfig();
  const candidates = [];
  const userDir = cfg && cfg.tts && cfg.tts.pack_dir;
  if (userDir) candidates.push(userDir);   // 사용자가 설정에서 지정한 경로 우선
  for (const name of PACK_NAMES) {
    candidates.push(PACKAGED ? path.join(process.resourcesPath, 'tts', name)
                             : path.join(REPO, 'dist_tts', name));
  }
  for (const dir of candidates) {
    if (!dir) continue;
    // venv python 은 Scripts/python.exe(표준). 혹시 모를 임베디드 배치 대비 루트도 폴백.
    let py = path.join(dir, 'python', 'Scripts', 'python.exe');
    if (!fs.existsSync(py)) py = path.join(dir, 'python', 'python.exe');
    const be = path.join(dir, 'backend.py');
    if (fs.existsSync(py) && fs.existsSync(be)) return { dir, py, backend: be };
  }
  return null;
}

let mainWin = null;
let secondWin = null;

// ── 세컨드 창 상태 영속 (IPC-05) ────────────────────────────────────────────
// electron-store 를 새로 넣지 않고 userData 아래 JSON 한 장으로 처리한다
// (의존성 추가 없이 같은 목적 달성 — 창 bounds·피벗·VRM 토글).
const SECOND_STATE_DEFAULT = { pivot: false, vrm: true, bounds: null, display: SECOND_DISPLAY };
let secondState = Object.assign({}, SECOND_STATE_DEFAULT);
function secondStatePath() {
  try { return path.join(app.getPath('userData'), 'second-window.json'); } catch (e) { return null; }
}
function loadSecondState() {
  const p = secondStatePath();
  try {
    if (p && fs.existsSync(p)) {
      secondState = Object.assign({}, SECOND_STATE_DEFAULT, JSON.parse(fs.readFileSync(p, 'utf8')));
    }
  } catch (e) { console.warn('[second] state load fail', e.message); }
}
let saveTimer = null;
function saveSecondState(patch) {
  Object.assign(secondState, patch || {});
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    const p = secondStatePath();
    if (!p) return;
    try { fs.writeFileSync(p, JSON.stringify(secondState, null, 2), 'utf8'); }
    catch (e) { console.warn('[second] state save fail', e.message); }
  }, 400);
}

// ── Python 백엔드(WebSocket) 기동 — 채팅/음성/LLM 담당 ──
let pyProc = null;
function startBackend() {
  try {
    const env = Object.assign({}, process.env);
    delete env.ELECTRON_RUN_AS_NODE;   // 자식 python 에 영향 없도록(안전)
    env.PYTHONIOENCODING = 'utf-8';     // cp949(한국어 Windows) stdout 인코딩 에러 방지
                                        // — GPT-SoVITS 가 출력하는 중국어 문자로 TTS 가 죽던 문제
    env.PYTHONUTF8 = '1';
    const pack = findTtsPack();
    if (pack) {
      // 고품질 음성 팩 설치됨: 팩의 python 으로 backend.py 실행 → torch+GPT-SoVITS 동작.
      // cwd=팩 폴더(backend.py 의 ROOT 가 그 옆 main/GPT-SoVITS/TTS_Models 를 찾게).
      console.log('[py] launching via TTS pack:', pack.py);
      pyProc = spawn(pack.py, [pack.backend, String(WS_PORT)], { cwd: pack.dir, env });
    } else if (PACKAGED) {
      // 배포(팩 없음): 동봉된 경량 PyInstaller 백엔드 exe(pyttsx3). cwd=exe 폴더.
      const exe = path.join(BACKEND_DIR, 'MivisBackend.exe');
      console.log('[py] launching backend exe:', exe);
      pyProc = spawn(exe, [String(WS_PORT)], { cwd: BACKEND_DIR, env });
    } else {
      // 개발(팩 없음): 시스템 python 으로 backend.py 실행(현행).
      pyProc = spawn('python', [path.join(__dirname, 'backend.py'), String(WS_PORT)],
        { cwd: REPO, env });
    }
    pyProc.stdout.on('data', (d) => console.log('[py]', String(d).trim()));
    pyProc.stderr.on('data', (d) => console.error('[py-err]', String(d).trim()));
    pyProc.on('exit', (code) => console.log('[py] exited', code));
  } catch (e) { console.error('backend spawn fail', e); }
}
function stopBackend() { if (pyProc) { try { pyProc.kill(); } catch (e) {} pyProc = null; } }

app.on('render-process-gone', (e, wc, d) => console.error('[render-process-gone]', d));
app.on('child-process-gone', (e, d) => console.error('[child-process-gone]', d));

// webview 안의 사이트가 window.open / target=_blank / 팝업으로 '새 최상위 창'을 열어
// MIVIS UI 전체를 덮어버리는 것을 막는다. 새 창은 항상 거부하고, 진짜 http(s) URL 이면
// 같은 webview 안에서 이동시킨다(탭 밖으로 튀어나오지 않게). webview 타입에만 적용.
app.on('web-contents-created', (event, contents) => {
  try {
    if (contents.getType && contents.getType() === 'webview') {
      contents.setWindowOpenHandler(({ url }) => {
        if (url && /^https?:\/\//i.test(url)) {
          try { contents.loadURL(url); } catch (e) {}
        }
        return { action: 'deny' };
      });
    }
  } catch (e) {}
});

/** 지정 인덱스의 디스플레이(없으면 primary)의 작업 영역. */
function displayArea(idx) {
  try {
    const all = screen.getAllDisplays();
    const d = all[idx] || screen.getPrimaryDisplay();
    return d.workArea || d.bounds;
  } catch (e) {
    return { x: 0, y: 0, width: 1500, height: 900 };
  }
}

function createWindow() {
  const area = displayArea(MAIN_DISPLAY);
  const win = new BrowserWindow({
    x: area.x, y: area.y,
    width: Math.min(1500, area.width), height: Math.min(900, area.height),
    backgroundColor: '#12100F',   // tokens.css --bg (첫 페인트 플래시 방지)
    fullscreen: !WINDOWED,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: false,   // PoC 단순화: preload 가 page window 에 직접 shim 주입
      nodeIntegration: false,
      webviewTag: true,
      // 세컨드 창을 만지는 동안 메인이 백그라운드가 되면 Chromium 이 타이머를 1초로
      // 클램프한다 → 시계·리소스 패널·세컨드로 보내는 하트비트가 같이 밀린다.
      backgroundThrottling: false,
    },
  });
  mainWin = win;
  win.loadFile(path.join(STATIC, 'index.html'));

  // 메인 창을 닫으면 세컨드도 같이 내린다 — 세컨드만 남아 앱이 살아 있는 상태 방지.
  win.on('closed', () => {
    mainWin = null;
    if (secondWin && !secondWin.isDestroyed()) { try { secondWin.close(); } catch (e) {} }
  });

  // 창이 OS 포커스를 다시 받았는데(Alt+Tab 복귀·작업표시줄 클릭·<webview>/iframe 자식에서
  // 빠져나옴) Chromium 이 그 포커스를 페이지 web contents 로 내려주지 않아 채팅 textarea 가
  // '죽은' 채로 남고, 한 번 더 Alt+Tab 해야 풀리는 문제 — 포커스를 최상위 web contents 로
  // 직접 내려보내 근원에서 해결한다. (electron/electron 공인 워크어라운드: webContents.focus())
  win.on('focus', () => {
    try {
      if (!win.webContents.isDevToolsFocused()) win.webContents.focus();
    } catch (e) { /* noop */ }
  });

  if (PROBE) {
    win.webContents.once('did-finish-load', () => {
      // 채팅 메시지 전송 → Python WS → 스트리밍 에코가 채팅에 표시되는지 검증
      setTimeout(() => {
        win.webContents.executeJavaScript(
          "window.pywebview.api.on_send_message('안녕, 한 문장으로 자기소개 해줘')"
        ).catch(() => {});
      }, 13000);   // 실제 백엔드 import+서비스 초기화 대기
      setTimeout(async () => {
        try {
          const n = await win.webContents.executeJavaScript(
            "document.querySelectorAll('#chat-area .message-row').length");
          console.log('CHAT_ROWS=' + n);
          fs.writeFileSync(path.join(__dirname, '_poc3.png'), (await win.webContents.capturePage()).toPNG());
          console.log('SHOT_SAVED');
        } catch (e) { console.error('capture fail', e); }
        app.quit();
      }, 24000);
    });
  }
}

// ════════════════════════════════════════════════════════════════════════════
// 세컨드 스크린 창 (MIVIS_세컨드스크린_요구사항설계서.md)
// ════════════════════════════════════════════════════════════════════════════

function createSecondWindow() {
  if (NO_SECOND) return;
  if (secondWin && !secondWin.isDestroyed()) { secondWin.focus(); return; }

  const idx = (secondState.display != null) ? secondState.display : SECOND_DISPLAY;
  const area = displayArea(idx);
  // 저장된 bounds 가 지금 붙어 있는 모니터 안에 들어올 때만 복원한다(모니터를 뺐다 껴도 안전).
  const saved = secondState.bounds;
  const usable = saved && saved.width > 300 && saved.height > 200
    && saved.x >= area.x - 40 && saved.x < area.x + area.width;

  secondWin = new BrowserWindow({
    x: usable ? saved.x : area.x,
    y: usable ? saved.y : area.y,
    width: usable ? saved.width : area.width,
    height: usable ? saved.height : area.height,
    backgroundColor: '#12100F',   // tokens.css --bg
    title: 'MIVIS — 세컨드 스크린',
    fullscreen: !WINDOWED && !usable && !SINGLE_MODE,
    autoHideMenuBar: true,
    show: !SINGLE_MODE,           // 싱글모니터: 숨긴 채 준비 → 토글로만 등장
    webPreferences: {
      preload: path.join(__dirname, 'preload_second.js'),
      contextIsolation: true,     // NFR-SEC-01 — 메인 창과 달리 새 코드라 제대로 격리
      nodeIntegration: false,
      sandbox: false,             // preload 에서 ipcRenderer 사용
      // 세컨드는 '곁눈질 감시' 화면이라 포커스가 거의 없다. Chromium 기본값은 비포커스·가려진
      // 창의 setTimeout 을 1초로 클램프하고 rAF 를 멈춘다 → 시계·게이지·로그가 밀린다.
      // 상주 대시보드에서는 이게 곧 오작동이므로 끈다.
      backgroundThrottling: false,
    },
  });

  secondWin.loadFile(path.join(STATIC, 'second.html'));

  const remember = () => {
    if (!secondWin || secondWin.isDestroyed() || secondWin.isFullScreen()) return;
    // --windowed 는 개발·검수용 모드다. 여기서 저장하면 그 bounds 가 남아서 다음 정식 실행이
    // 키오스크 풀스크린으로 안 뜬다(실제로 그렇게 깨졌었다). 개발 모드는 기억하지 않는다.
    if (WINDOWED) return;
    saveSecondState({ bounds: secondWin.getBounds(), display: idx });
  };
  secondWin.on('resize', remember);
  secondWin.on('move', remember);
  secondWin.on('closed', () => { secondWin = null; });

  // 최신 지표 스냅샷을 바로 한 장 밀어 첫 화면이 '—' 로 남지 않게 한다.
  secondWin.webContents.once('did-finish-load', () => {
    if (statsCache) sendSecond('second:stats', statsCache);
  });
}

function sendSecond(channel, payload) {
  if (secondWin && !secondWin.isDestroyed()) {
    try { secondWin.webContents.send(channel, payload); } catch (e) { /* noop */ }
  }
}
function sendMain(channel, payload) {
  if (mainWin && !mainWin.isDestroyed()) {
    try { mainWin.webContents.send(channel, payload); } catch (e) { /* noop */ }
  }
}

// ── IPC-01 지표 단일 수집 ────────────────────────────────────────────────────
// systeminformation 호출은 메인 프로세스에서 **한 번만** 돈다. 두 창은 브로드캐스트를
// 받고, 기존 api:sys_stats(메인 UI sysmon.js)는 이 캐시를 그대로 돌려준다 → 중복 폴링 없음.
//
// ⚠ 주기 설계의 근거 — NFR-PRF-01(유휴 CPU 2%)
// Windows 에서 si.mem() / si.networkStats() / si.fsSize() / si.cpuTemperature() 는 매 호출마다
// **powershell.exe 를 spawn** 한다(측정: 호출당 240~320ms 벽시계). 이걸 1초 틱에 두 개씩 넣었더니
// 유휴 CPU 가 2.67% 로 예산을 넘겼다. 그래서 1초 경로에서 systeminformation 을 전부 걷어내고
// **spawn 이 없는 Node os 내장 API** 로 바꿨다.
//
//   1초  (spawn 0회) : os.cpus() 델타 → CPU% · os.totalmem/freemem → 메모리 · os.uptime
//   3초  (spawn 1회) : networkStats — 상하행 속도. OS 카운터라 내장 API 로 대체 불가
//   6초  (spawn 0~1) : processes — 상위 프로세스 (si 내부 캐시가 있어 대체로 저렴)
//   30초 (spawn 2회) : fsSize(디스크) · inetLatency(지연). 둘 다 천천히 변한다
//   cpuTemp          : 3회 시도해서 계속 null 이면(대부분의 데스크톱 Windows) 영구 중단
const FAST_MS = 1000;
const NET_MS = 3000;
const PROC_MS = 6000;
const RARE_MS = 30000;

let statsCache = null;
let cpuStatic = null;      // {cores, ghz} — 하드웨어 고정값
let slowPart = {
  procs: [], diskUsed: null, diskTotal: null, diskMount: null,
  cpuTemp: null, netUp: 0, netDown: 0, ping: null,
};
let tempTries = 0, tempEnabled = true;
let netBusy = false, procBusy = false, rareBusy = false;

// os.cpus() 는 코어별 누적 시간(ms)을 준다. 델타로 사용률을 직접 계산 — 자식 프로세스 0개.
let lastCpu = null;
function cpuPercent() {
  const cpus = os.cpus();
  if (!cpus || !cpus.length) return null;
  let idle = 0, total = 0;
  for (const c of cpus) {
    const t = c.times;
    idle += t.idle;
    total += t.user + t.nice + t.sys + t.idle + t.irq;
  }
  const prev = lastCpu;
  lastCpu = { idle, total };
  if (!prev) return null;                       // 첫 호출은 기준점만 잡는다
  const dt = total - prev.total;
  if (dt <= 0) return null;
  const pct = (1 - (idle - prev.idle) / dt) * 100;
  return Math.round(Math.max(0, Math.min(100, pct)) * 10) / 10;
}

async function initCpuStatic() {
  try {
    const c = await si.cpu();                   // 1회성 — 코어 수/클럭은 변하지 않는다
    cpuStatic = { cores: c.cores || c.physicalCores || null, ghz: c.speed || null };
  } catch (e) {
    const cpus = os.cpus();                     // 폴백: 코어 수만이라도
    cpuStatic = { cores: cpus ? cpus.length : null, ghz: (cpus && cpus[0] && cpus[0].speed) ? cpus[0].speed / 1000 : null };
  }
}

async function netTick() {
  if (netBusy) return;
  netBusy = true;
  try {
    const net = await si.networkStats().catch(() => null);
    const nif = (Array.isArray(net) && net[0]) || null;
    if (nif) {
      slowPart.netUp = nif.tx_sec || 0;
      slowPart.netDown = nif.rx_sec || 0;
    }
  } catch (e) { /* noop */ }
  netBusy = false;
}

async function procTick() {
  if (procBusy) return;
  procBusy = true;
  try {
    const procs = await si.processes().catch(() => null);
    if (procs && procs.list) {
      slowPart.procs = procs.list
        .filter((p) => !/^(System Idle Process|Idle)$/i.test(String(p.name || '').trim()))
        .sort((a, b) => (b.cpu || 0) - (a.cpu || 0))
        .slice(0, 5)
        .map((p) => ({
          name: String(p.name || '').replace(/\.exe$/i, ''),
          cpu: Math.round((p.cpu || 0) * 10) / 10,
          mem: Math.round((p.mem || 0) * 10) / 10,
          memBytes: p.memRss != null ? p.memRss * 1024 : null,
        }));
    }
  } catch (e) { /* noop */ }
  procBusy = false;
}

async function rareTick() {
  if (rareBusy) return;
  rareBusy = true;
  try {
    const jobs = [
      si.fsSize().catch(() => null),
      si.inetLatency().catch(() => null),
      tempEnabled ? si.cpuTemperature().catch(() => null) : Promise.resolve(null),
    ];
    const [fs_, ping, temp] = await Promise.all(jobs);

    if (Array.isArray(fs_) && fs_.length) {
      // 시스템 드라이브 우선, 없으면 가장 큰 볼륨
      const sys = fs_.find((f) => /^(c:|\/)$/i.test(String(f.mount || '').trim()))
        || fs_.slice().sort((a, b) => (b.size || 0) - (a.size || 0))[0];
      if (sys) {
        slowPart.diskUsed = sys.used || 0;
        slowPart.diskTotal = sys.size || 0;
        slowPart.diskMount = sys.mount || null;
      }
    }
    slowPart.ping = (ping != null && ping > 0) ? Math.round(ping) : null;

    if (tempEnabled) {
      const t = (temp && temp.main != null && temp.main > 0) ? temp.main : null;
      slowPart.cpuTemp = t;
      // 대부분의 데스크톱 Windows 는 센서를 안 내준다. 계속 물어봐야 powershell 만 켜진다.
      if (t == null && ++tempTries >= 3) {
        tempEnabled = false;
        console.log('[metrics] cpuTemperature 미지원 — 폴링 중단 (표시는 온도 —)');
      }
    }
  } catch (e) { /* noop */ }
  rareBusy = false;
}

/** 1초 틱 — 자식 프로세스를 하나도 안 띄운다. FR-MET-06 갱신 주기의 주역. */
function fastTick() {
  const ipinfo = primaryIPv4();
  const total = os.totalmem();
  const free = os.freemem();       // Windows: GlobalMemoryStatusEx().ullAvailPhys = 작업관리자 '사용 가능'

  statsCache = {
    ok: true,
    cpu: cpuPercent(),
    cpuCores: cpuStatic ? cpuStatic.cores : null,
    cpuGhz: cpuStatic ? cpuStatic.ghz : null,
    cpuTemp: slowPart.cpuTemp,
    memUsed: total ? total - free : null,
    memTotal: total || null,
    diskUsed: slowPart.diskUsed,
    diskTotal: slowPart.diskTotal,
    diskMount: slowPart.diskMount,
    netUp: slowPart.netUp,
    netDown: slowPart.netDown,
    ping: slowPart.ping,
    ipv4: ipinfo.ip,
    iface: ipinfo.iface,
    uptime: os.uptime(),
    node: os.hostname(),
    platform: process.platform,
    procs: slowPart.procs,
  };
  sendSecond('second:stats', statsCache);
}

function startSampler() {
  cpuPercent();                    // 기준점
  initCpuStatic();
  netTick(); procTick(); rareTick();
  setInterval(fastTick, FAST_MS);
  setInterval(netTick, NET_MS);
  setInterval(procTick, PROC_MS);
  setInterval(rareTick, RARE_MS);
}

// ── 세컨드 → Python (메인 창의 WS 를 빌려 씀) ────────────────────────────────
// ws_gui.py 가 연결을 하나만 보관하므로 세컨드 창은 자체 WS 를 열지 않는다.
const PY_TIMEOUT_MS = 6000;
let pyReqSeq = 0;
const pyPending = new Map();

ipcMain.handle('second:py', (e, method, args) => {
  if (!mainWin || mainWin.isDestroyed()) {
    return Promise.resolve({ ok: false, reason: 'no_main' });   // D-5 단독 실행
  }
  const id = ++pyReqSeq;
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      pyPending.delete(id);
      resolve({ ok: false, reason: 'timeout' });
    }, PY_TIMEOUT_MS);
    pyPending.set(id, { resolve, timer });
    sendMain('second:py-request', { id, method, args: args || [] });
  });
});

ipcMain.on('second:py-response', (e, msg) => {
  if (!msg || msg.id == null) return;
  const slot = pyPending.get(msg.id);
  if (!slot) return;
  pyPending.delete(msg.id);
  clearTimeout(slot.timer);
  slot.resolve(msg.error ? { ok: false, reason: String(msg.error) } : (msg.result || { ok: false }));
});

// ── IPC-02/04 메인 → 세컨드 (캐릭터 상태·세션·지연) ──────────────────────────
ipcMain.on('second:char', (e, payload) => sendSecond('second:char', payload));

// ── IPC-03 세컨드 → 메인 대화 컨텍스트 ──────────────────────────────────────
ipcMain.on('second:event', (e, payload) => {
  sendMain('second:device-event', payload);   // 메인 preload 가 WS 로 Python 에 전달
});

// ── 세컨드 창 제어 ──────────────────────────────────────────────────────────
ipcMain.on('second:pivot', (e, on) => saveSecondState({ pivot: !!on }));
ipcMain.on('second:save-state', (e, patch) => saveSecondState(patch));
ipcMain.handle('second:get-state', () => ({
  pivot: !!secondState.pivot,
  vrm: secondState.vrm !== false,
  single: SINGLE_MODE,          // 싱글모니터면 세컨드 상단바에 '채팅으로'가 뜬다
}));
ipcMain.handle('second:config', () => {
  const c = _readConfig();
  return (c && c.ui && c.ui.second) || {};
});
ipcMain.on('second:open-settings', () => {
  // 설정은 메인 UI 의 HTML 탭이 담당한다 — 메인 창을 띄우고 설정 탭을 연다.
  if (mainWin && !mainWin.isDestroyed()) {
    mainWin.show(); mainWin.focus();
    sendMain('second:open-settings', true);
  }
});

// 싱글 모니터 토글(app.py _toggle_view) — 메인 숨기고 세컨드 표시
ipcMain.on('second:show', () => {
  if (!secondWin || secondWin.isDestroyed()) createSecondWindow();
  if (!secondWin) return;
  if (SINGLE_MODE && !WINDOWED) { try { secondWin.setFullScreen(true); } catch (e) {} }
  secondWin.show();
  secondWin.focus();
});

// 세컨드 → 메인 복귀 (싱글 모니터에서만 노출되는 '채팅으로')
ipcMain.on('second:back-to-main', () => {
  if (secondWin && !secondWin.isDestroyed()) {
    try { if (secondWin.isFullScreen()) secondWin.setFullScreen(false); } catch (e) {}
    secondWin.hide();
  }
  if (mainWin && !mainWin.isDestroyed()) { mainWin.restore(); mainWin.show(); mainWin.focus(); }
});

// ─── window.pywebview.api 대체 IPC 핸들러 ───
ipcMain.handle('api:get_map_client_id', () => {
  try {
    const c = JSON.parse(fs.readFileSync(path.join(REPO, 'config.json'), 'utf8'));
    return (c.naver && c.naver.client_id) || '';
  } catch (e) { return ''; }
});
['on_ready', 'on_voice_toggle', 'on_reset', 'on_open_bdi_debug',
 'on_open_settings', 'on_exit', 'on_toggle_view'].forEach(m => ipcMain.handle('api:' + m, () => {}));
ipcMain.handle('api:on_send_message', (e, text) => { console.log('send_chat_message:', text); });
ipcMain.handle('api:open_app', () => ({ ok: true }));
ipcMain.handle('api:open_url_external', (e, url) => {
  const u = String(url || '').trim();
  if (!u) return { ok: false, error: 'empty url' };
  const candidates = [
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  ];
  for (const p of candidates) {
    try {
      if (fs.existsSync(p)) {
        spawn(p, [u], { detached: true, stdio: 'ignore' }).unref();
        return { ok: true };
      }
    } catch (_) {}
  }
  try { spawn('cmd', ['/c', 'start', '', u], { detached: true, stdio: 'ignore' }).unref(); return { ok: true }; }
  catch (e2) { return { ok: false, error: String(e2) }; }
});

// 파일탐색 — Node fs 로 직접 (Python 불필요)
ipcMain.handle('api:fs_list', (e, p) => {
  try {
    let base = (p && fs.existsSync(p)) ? p : os.homedir();
    if (fs.statSync(base).isFile()) base = path.dirname(base);
    const names = fs.readdirSync(base);
    const entries = [];
    for (const name of names) {
      const full = path.join(base, name);
      let isDir = false, size = 0;
      try { const st = fs.statSync(full); isDir = st.isDirectory(); size = isDir ? 0 : st.size; }
      catch (_) { continue; }
      entries.push({ name, path: full, is_dir: isDir, size });
      if (entries.length >= 500) break;
    }
    entries.sort((a, b) => (a.is_dir !== b.is_dir) ? (a.is_dir ? -1 : 1)
      : a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
    const parent = path.dirname(base);
    return { ok: true, path: base, parent: parent !== base ? parent : null,
             home: os.homedir(), entries, truncated: names.length > entries.length };
  } catch (err) { return { ok: false, error: String(err) }; }
});
ipcMain.handle('api:fs_read', (e, p) => {
  try {
    const st = fs.statSync(p);
    if (!st.isFile()) return { ok: false, error: '파일이 아닙니다.' };
    if (st.size > FS_MAX_EDIT_BYTES) {
      return { ok: false, error: '편집기 한도 초과 (' + (st.size / 1048576).toFixed(1)
        + 'MB / 최대 ' + (FS_MAX_EDIT_BYTES / 1048576) + 'MB)' };
    }
    return { ok: true, path: p, name: path.basename(p), content: fs.readFileSync(p, 'utf8'), size: st.size };
  } catch (err) { return { ok: false, error: String(err) }; }
});
ipcMain.handle('api:fs_save', (e, p, content) => {
  try { fs.writeFileSync(p, content, 'utf8'); return { ok: true, path: p, size: Buffer.byteLength(content) }; }
  catch (err) { return { ok: false, error: String(err) }; }
});

// 시스템 모니터 — PANEL(CPU/메모리/프로세스/네트워크) 실시간 값.
// IPC-01: 수집은 startSampler() 하나뿐이다. 여기서는 캐시만 돌려준다 — 메인 UI 의
// sysmon.js 가 2.5초마다 불러도 systeminformation 이 다시 돌지 않는다(중복 폴링 금지).
ipcMain.handle('api:sys_stats', () => statsCache || { ok: false, error: 'not sampled yet' });

// 콘솔 — Node child_process(PowerShell) 로 직접
ipcMain.handle('api:term_init', () => ({ ok: true, cwd: PROJECT_ROOT }));
ipcMain.handle('api:term_run', (e, command, cwd) => new Promise((resolve) => {
  const base = (cwd && fs.existsSync(cwd)) ? cwd : PROJECT_ROOT;
  const q = base.replace(/'/g, "''");
  const ps = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
    + "$ErrorActionPreference='Continue'; Set-Location -LiteralPath '" + q + "'; "
    + command + " ; Write-Output ('<<<JVCWD>>>' + (Get-Location).Path)";
  execFile('powershell', ['-NoProfile', '-NonInteractive', '-Command', ps],
    { timeout: 60000, encoding: 'utf8', maxBuffer: 10 * 1024 * 1024 },
    (err, stdout, stderr) => {
      let out = stdout || '', newCwd = base;
      const idx = out.lastIndexOf('<<<JVCWD>>>');
      if (idx !== -1) {
        const tail = out.slice(idx + 11).trim();
        if (tail) newCwd = tail.split(/\r?\n/)[0].trim();
        out = out.slice(0, idx).replace(/\r?\n+$/, '');
      }
      if (stderr && stderr.trim()) out += (out ? '\n' : '') + stderr.trim();
      resolve({ ok: true, cwd: newCwd, output: out });
    });
}));

// 콘솔 Tab 자동완성 — PowerShell CommandCompletion (경로/cmdlet/파라미터)
ipcMain.handle('api:term_complete', (e, line, cwd) => new Promise((resolve) => {
  const base = (cwd && fs.existsSync(cwd)) ? cwd : PROJECT_ROOT;
  const q = base.replace(/'/g, "''");
  const lineLit = String(line == null ? '' : line).replace(/'/g, "''");
  const ps = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
    + "Set-Location -LiteralPath '" + q + "'; "
    + "$l='" + lineLit + "'; "
    + "$r=[System.Management.Automation.CommandCompletion]::CompleteInput($l,$l.Length,$null); "
    + "$m=@($r.CompletionMatches | ForEach-Object { $_.CompletionText }); "
    + "(@{ ri=$r.ReplacementIndex; rl=$r.ReplacementLength; matches=$m } | ConvertTo-Json -Compress)";
  execFile('powershell', ['-NoProfile', '-NonInteractive', '-Command', ps],
    { timeout: 8000, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024 },
    (err, stdout) => {
      try {
        const data = JSON.parse((stdout || '').trim());
        let m = data.matches;
        if (m == null || m === '') m = [];
        else if (!Array.isArray(m)) m = [m];
        resolve({ ok: true, ri: data.ri || 0, rl: data.rl || 0, matches: m });
      } catch (_) {
        resolve({ ok: false, matches: [] });
      }
    });
}));

// 렌더러(WS의 mivisExit/Hide/Show) → 창 제어
ipcMain.on('mivis-exit', () => { stopBackend(); app.quit(); });
ipcMain.on('mivis-hide', () => { if (mainWin) mainWin.minimize(); });
ipcMain.on('mivis-show', () => { if (mainWin) { mainWin.restore(); mainWin.show(); } });

app.whenReady().then(() => {
  // 임베드 표시(Electron/앱 토큰)를 UA 에서 제거 → 구글 로그인 등 호환성↑ (순수 Chrome UA 처럼)
  try {
    app.userAgentFallback = app.userAgentFallback
      .replace(/ Electron\/[\d.]+/, '')
      .replace(/ mivis-electron-poc\/[\d.]+/i, '');
  } catch (e) { /* noop */ }
  loadSecondState();
  // --second-only 는 세컨드 렌더러만 확인하는 모드다. Python 백엔드(:8137)를 띄우면
  // 이미 돌고 있는 본체와 포트가 겹치므로 spawn 하지 않는다(D-5 단독 실행).
  if (!SECOND_ONLY) startBackend();
  startSampler();                       // IPC-01 지표 단일 수집
  if (!SECOND_ONLY) createWindow();
  createSecondWindow();                 // 세컨드 스크린 (NO_SECOND 면 내부에서 무시)
});
app.on('window-all-closed', () => { stopBackend(); app.quit(); });
app.on('before-quit', stopBackend);
