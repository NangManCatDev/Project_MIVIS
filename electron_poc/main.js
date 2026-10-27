// [PoC step-2] 우리 진짜 index.html 을 Electron 에 띄우고, window.pywebview.api 를
// IPC→Node 로 제공해 파일탐색/콘솔이 실제 동작하는지 검증.
const { app, BrowserWindow, ipcMain, screen, Notification, dialog } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { execFile, spawn } = require('child_process');
const { pathToFileURL } = require('url');   // 창 이탈 가드가 '앱 자신의 문서'를 판정할 때 쓴다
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
// ELECTRON_RUN_AS_NODE=1 이면 require('electron') 이 app 없는 껍데기를 준다(순수 Node 모드).
// 그 상태로는 창을 못 띄우므로 어차피 못 도는데, 여기서 죽으면 원인이 안 보인다 — 먼저 말한다.
if (!app || typeof app.getPath !== 'function') {
  console.error('[mivis] Electron app 객체가 없습니다. ELECTRON_RUN_AS_NODE 를 비우고 실행하세요.');
  process.exit(1);
}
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
// Windows 는 AppUserModelID 가 없으면 토스트 알림을 띄우지 않는다(조용히 무시된다).
// 패키징본은 electron-builder 가 appId 로 설정해 주지만 개발 실행에는 아무도 안 해 준다.
if (process.platform === 'win32') app.setAppUserModelId('com.mivis.app');
_migrateUserData();
app.setPath('userData', USER_DATA);

// ① 두 번째 실행 막기(아래 killPortOwner 주석의 ①) — 주석으로만 약속돼 있고 구현이 없었다. 그래서 바로가기를
//   두 번 누르면 두 번째가 첫 실행의 백엔드를 죽이고 새 토큰으로 띄워, 첫 창이 재접속을 영영 거절당하는 먹통이 됐다
//   (같은 userData 의 LevelDB 잠금 충돌도). 잠금은 userData 기준이라 setPath 바로 뒤에 둔다.
//   두 번째 실행은 첫 창을 앞으로 꺼내 주고 아무것도 띄우지 않고 끝난다.
if (!app.requestSingleInstanceLock()) {
  app.exit(0);
  return;   // CommonJS 모듈 최상위 — 백엔드 기동·창 생성을 아예 돌리지 않는다
}
app.on('second-instance', () => {
  try {
    if (mainWin && !mainWin.isDestroyed()) {
      if (mainWin.isMinimized()) mainWin.restore();
      mainWin.show();
      mainWin.focus();
    }
  } catch (_) { /* noop */ }
});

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

// ── UI 시각 검증용 스크린샷 모드 ────────────────────────────────────────────
//   --shot            창을 띄우고 잠시 안정시킨 뒤 PNG 로 캡처하고 종료
//   --shot-delay=N    캡처 전 대기(ms, 기본 9000 — 백엔드 초기화·첫 렌더 여유)
//   --shot-dir=PATH   저장 폴더(기본 electron_poc/_shots)
// UI 를 고칠 때마다 사람이 눈으로 보지 않고도 회귀를 잡기 위한 개발 도구다.
// PROBE 와 달리 대화를 보내지 않으므로 짧고 부작용이 없다.
const SHOT = process.argv.includes('--shot');
const _argVal = (name, dflt) => {
  const hit = process.argv.find((a) => a.startsWith(name + '='));
  return hit ? hit.slice(name.length + 1) : dflt;
};
const SHOT_DELAY = parseInt(_argVal('--shot-delay', '9000'), 10) || 9000;
const SHOT_DIR = _argVal('--shot-dir', path.join(__dirname, '_shots'));

const WINDOWED = PROBE || SHOT || process.argv.includes('--windowed');   // 그 외엔 풀스크린(키오스크)

// ── 세컨드 스크린 (MIVIS_세컨드스크린_요구사항설계서.md) ──
// 기존 PyQt5 보조 UI(visualize_screen)를 대체하는 별도 BrowserWindow.
//   --no-second   : 세컨드 창을 띄우지 않음
//   --second-only : 세컨드 창만 띄움(단독 검수 — D-5 단독 실행 허용)
const NO_SECOND = PROBE || process.argv.includes('--no-second');
const SECOND_ONLY = process.argv.includes('--second-only');
// 디스플레이 인덱스: run.py 가 config.json(ui.second_display)을 읽어 환경변수로 넘긴다.
// ⚠ `parseInt(...) || 1` 로 쓰지 말 것 — 0 이 falsy 라 **0번 모니터를 고를 수 없다.**
//   숫자인지만 보고 0 을 그대로 살린다.
function _dispIdx(raw, dflt) {
  const v = parseInt(raw, 10);
  return Number.isFinite(v) && v >= 0 ? v : dflt;
}
const MAIN_DISPLAY = _dispIdx(process.env.MIVIS_MAIN_DISPLAY, 0);
const SECOND_DISPLAY = _dispIdx(process.env.MIVIS_SECOND_DISPLAY, 1);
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
// 이 실행에서만 유효한 WS 접속 토큰. 백엔드는 이 토큰 없이 붙는 연결을 거절한다 —
// 없으면 같은 PC 의 아무 웹페이지가 ws://127.0.0.1:8137/ws 에 붙어 settings_get_config 로
// 평문 API 키를 읽어갈 수 있다(WebSocket 은 CORS 를 안 받는다).
// process.env 에 넣어 두면 백엔드(spawn env)와 렌더러(preload) 양쪽이 같은 값을 본다.
const WS_TOKEN = require('crypto').randomBytes(24).toString('hex');
process.env.MIVIS_WS_TOKEN = WS_TOKEN;

// ⚠ 토큰을 도입한 뒤로 **잔여 백엔드가 치명적**이 됐다. 예전엔 새 렌더러가 옛 백엔드에
//   그냥 붙어 (옛 코드로나마) 돌았지만, 이제 옛 백엔드는 옛 토큰만 알아서 새 렌더러를
//   영원히 거절한다 = 앱이 먹통. 두 겹으로 막는다.
//   ① 두 번째 인스턴스 자체를 막는다(아래 requestSingleInstanceLock).
//   ② 그래도 남아 있는 orphan 은 백엔드를 띄우기 전에 정리한다(killPortOwner).
function killPortOwner(port) {
  // Windows 전용. netstat 으로 LISTENING 소유자를 찾아 종료한다.
  // 이 포트는 우리 것이므로(8137 고정) 잡고 있는 건 이전 실행의 잔여 백엔드다.
  try {
    const { execSync } = require('child_process');
    const out = execSync('netstat -ano -p tcp', { encoding: 'utf8', timeout: 5000 });
    const pids = new Set();
    out.split(/\r?\n/).forEach((line) => {
      const m = line.match(/^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)/i);
      if (m && Number(m[1]) === port) pids.add(m[2]);
    });
    pids.forEach((pid) => {
      if (String(pid) === String(process.pid)) return;
      console.log('[py] 잔여 백엔드 정리 pid=' + pid + ' (port ' + port + ')');
      try { execSync('taskkill /PID ' + pid + ' /T /F', { timeout: 5000, stdio: 'ignore' }); }
      catch (e) { console.warn('[py] 정리 실패 pid=' + pid, e && e.message); }
    });
    return pids.size > 0;
  } catch (e) {
    console.warn('[py] 포트 점유 검사 실패:', e && e.message);
    return false;
  }
}
const FS_MAX_EDIT_BYTES = 10 * 1024 * 1024;   // 편집기로 열 수 있는 최대 파일 크기(10MB)

// ─── config.json 은 **한 파일** 이어야 한다 ───────────────────────────────
// 예전에는 'TTS 팩'(dist_tts/<pack>/: 임베디드 python + GPT-SoVITS + 모델 + main 사본)이
// 있으면 그 안의 backend.py·config.json 이 정본이었다. 합성을 외부 엔진 서버로 넘기면서
// 팩이 존재할 이유가 사라졌고, **팩이 남아 있으면 레포를 고쳐도 옛 사본이 계속 실행되는
// 함정**만 남는다. 그래서 팩을 아예 보지 않는다 — 폴더가 디스크에 있어도 무해한 잔재다.
function configPath() {
  const cands = [];
  cands.push(path.join(BACKEND_DIR, 'config.json'));
  if (REPO !== BACKEND_DIR) cands.push(path.join(REPO, 'config.json'));
  for (const p of cands) {
    try { if (fs.existsSync(p)) return p; } catch (e) { /* 다음 후보 */ }
  }
  return path.join(REPO, 'config.json');
}

function _readConfig() {
  try {
    return JSON.parse(fs.readFileSync(configPath(), 'utf8')) || {};
  } catch (e) {
    return {};
  }
}

let mainWin = null;
let secondWin = null;

// ── 세컨드 창 상태 영속 (IPC-05) ────────────────────────────────────────────
// electron-store 를 새로 넣지 않고 userData 아래 JSON 한 장으로 처리한다
// (의존성 추가 없이 같은 목적 달성 — 창 bounds·피벗).
// display 기본값은 **null** 이어야 한다. 숫자로 두면 아래 '저장값 우선' 판정이 늘 참이 되어
// second-window.json 이 설정값을 영구히 이긴다(실측: 그 파일의 display:1 이 계속 이겼다).
const SECOND_STATE_DEFAULT = { pivot: false, bounds: null, display: null };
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
    // 이전 실행의 잔여 백엔드가 포트를 물고 있으면 새 토큰을 모르므로 반드시 치운다.
    if (killPortOwner(WS_PORT)) {
      const t0 = Date.now();
      while (Date.now() - t0 < 1500) { /* 포트가 풀릴 짧은 여유 */ }
    }
    if (PACKAGED) {
      // 배포: 동봉된 PyInstaller 백엔드 exe. cwd=exe 폴더.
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
    // python 이 PATH 에 없거나 백신이 백엔드 exe 를 격리하면 ENOENT 가 '비동기 error' 로 온다 — 리스너가 없으면
    // 메인 프로세스의 처리되지 않은 예외 대화상자가 뜨고 로딩 화면이 멈췄다(감사). 로딩 화면에 사유를 쓴다.
    pyProc.on('error', (err) => {
      console.error('[py] spawn error', err && err.code, err && err.message);
      const why = (err && err.code === 'ENOENT')
        ? (PACKAGED ? '백엔드 실행 파일이 없습니다(백신이 격리했는지 확인)' : 'python 을 찾지 못했습니다(PATH 확인)')
        : ('백엔드를 띄우지 못했습니다: ' + ((err && err.message) || err));
      try {
        if (mainWin && !mainWin.isDestroyed()) {
          mainWin.webContents.executeJavaScript(
            'window.bootStep && window.bootStep(' + JSON.stringify({ key: 'boot', state: 'err', detail: why }) + ')')
            .catch(() => {});
        }
      } catch (_) { /* noop */ }
    });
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
    const type = contents.getType && contents.getType();
    if (type === 'webview') {
      contents.setWindowOpenHandler(({ url, disposition }) => {
        // AI 브라우저의 **스크립트 팝업**(window.open + 창 크기 — 'Google 로 로그인' 같은 OAuth 창)은 진짜
        // 작은 창으로 연다. 같은 웹뷰로 열면 opener 가 사라져 로그인이 끝나도 원래 사이트로 결과가 안 돌아온다.
        // 팝업은 opener 의 session 을 물려받으므로 로그인은 AI 프로필에 남는다. 사람이 로그인하는 창이다.
        if (disposition === 'new-window' && isAgentWebContents(contents) && /^https?:\/\//i.test(url || '')) {
          return { action: 'allow', overrideBrowserWindowOptions: {
            width: 520, height: 720, autoHideMenuBar: true, title: '로그인',
            parent: (mainWin && !mainWin.isDestroyed()) ? mainWin : undefined } };
        }
        webviewOpenWindow(contents, url);
        return { action: 'deny' };
      });
      contents.on('before-input-event', (e, input) => webviewShortcut(contents, e, input));
      return;
    }
    if (type === 'window' && isAgentWebContents(contents)) {
      // 위에서 허용한 AI 브라우저 로그인 팝업. MIVIS 문서가 아니고 preload 도 없다 — 아래의 창 이탈 가드를
      // 걸면 로그인 도중 리디렉션이 전부 막힌다. 그 안에서 또 여는 창은 같은 창으로.
      contents.setWindowOpenHandler(({ url }) => {
        if (/^https?:\/\//i.test(url || '')) { try { contents.loadURL(url); } catch (e) { /* noop */ } }
        return { action: 'deny' };
      });
      return;
    }
    // ── MIVIS UI 자체(메인 창·세컨드 창)의 이탈 방지 ──
    // 가드가 webview 에만 걸려 있어서, 창이 다른 문서로 이동하는 것을 막는 것이
    // 아무것도 없었다. 뒤로가기도 주소창도 없는 창이라 그러면 앱을 껐다 켜야 한다.
    //
    // ⚠ 단순한 불편이 아니다. 메인 창은 contextIsolation:false 로 preload.js 를
    //   달고 있고(315-317행), 그 preload 는 window.pywebview.api 에 term_run
    //   (=PowerShell 실행)·fs_save 를 페이지 world 에 직접 주입한다(279-281행).
    //   **이동한 문서가 그것을 그대로 물려받는다.** 그런데 대화 속 링크 문자열은
    //   LLM 이 쓴다 — 스킴 없는 마크다운 링크(`//호스트/x.html`)는 DOMPurify 를
    //   통과해 file://호스트/x.html 로 풀린다(실측). 즉 스킴 접두사로 허용 목록을
    //   만들면 그 한 줄이 임의 명령 실행까지 이어진다.
    //
    // 그래서 허용은 **스킴이 아니라 '이 앱의 문서인가'** 로 판정한다.
    const OWN_DOCS = new Set([
      pathToFileURL(path.join(STATIC, 'index.html')).href.toLowerCase(),
      pathToFileURL(path.join(STATIC, 'second.html')).href.toLowerCase(),
    ]);
    const isOwn = (u) => {
      if (!u) return true;
      if (/^(about:blank$|devtools:)/i.test(u)) return true;
      try {
        const p = new URL(u);
        if (p.protocol !== 'file:') return false;    // http/localhost 도 여기선 남이다
        return OWN_DOCS.has((p.origin + p.pathname).toLowerCase())
            || OWN_DOCS.has((p.protocol + '//' + p.host + p.pathname).toLowerCase());
      } catch (e) { return false; }
    };
    // 막힌 이동을 어디로 보낼지. 세컨드 창에는 AI 브라우저가 없으므로(preload_second
    // 는 이 채널을 듣지도 않는다) **항상 메인 창**으로 보낸다. 안 그러면 세컨드에서는
    // 차단만 되고 갈 곳이 없어 '눌러도 아무 일 없음' 이 된다.
    const handoff = (url) => {
      if (!url || !/^https?:\/\//i.test(url)) return;    // http(s) 만 넘긴다
      try {
        const dest = (mainWin && !mainWin.isDestroyed()) ? mainWin.webContents : contents;
        dest.send('mivis-open-external', url);
        if (dest !== contents && mainWin) { mainWin.show(); mainWin.focus(); }
      } catch (err) {}
    };
    const guard = (e, url) => {
      if (isOwn(url)) return;
      e.preventDefault();
      handoff(url);
      console.warn('[nav-guard] 창 이탈 차단:', url);
    };
    contents.on('will-navigate', guard);
    // will-navigate 는 **메인 프레임 전용**이다. BDI_edu 는 메인 창 안의 iframe
    // (#edu-frame → http://127.0.0.1:8000)이라 그쪽 이동은 이 이벤트로 안 온다.
    contents.on('will-frame-navigate', (e) => {
      if (e.isMainFrame) return;                   // 메인 프레임은 위에서 이미 봤다
      if (isOwn(e.url) || /^https?:\/\/(127\.0\.0\.1|localhost)([:/]|$)/i.test(e.url || '')) return;
      e.preventDefault();
      handoff(e.url);
      console.warn('[nav-guard] 프레임 이탈 차단:', e.url);
    });
    contents.setWindowOpenHandler(({ url }) => {
      // 앱 자신의 오리진으로 향하는 팝업은 **예전처럼 그대로 연다.** 무조건 deny 하면
      // BDI_edu 의 target=_blank 미리보기 같은 것이 아무 반응 없는 죽은 클릭이 된다.
      if (isOwn(url) || /^https?:\/\/(127\.0\.0\.1|localhost)([:/]|$)/i.test(url || '')) {
        return { action: 'allow' };
      }
      handoff(url);
      return { action: 'deny' };
    });
  } catch (e) {}
});

// AI 브라우저의 partition(agent_browser.js partitionOf). 로그인 유지면 persist:, 끄면 메모리 전용.
const AGENT_PARTITIONS = ['persist:mivis-agent', 'mivis-agent'];
function isAgentWebContents(contents) {
  try {
    const { session } = require('electron');
    return AGENT_PARTITIONS.some((p) => contents.session === session.fromPartition(p));
  } catch (e) { return false; }
}

// AI 브라우저는 사람이 보는 브라우저가 아니라 **일하는** 브라우저다 — 광고·추적 요청을 막는다.
// 실측(2026-10-27): 뉴스 기사(USA Today) 하나가 광고 iframe 마다 렌더러를 띄워 프로세스가 50개 가까이
// 늘었고, 페이지 JS 가 바빠 본문 읽기(executeJavaScript)가 30초 넘게 돌아오지 않았다.
// 사용자의 MIVIS 브라우저(persist:mivis-browser)는 건드리지 않는다. 사이트 기능을 깰 수 있는 것
// (페이스북 SDK — 'Facebook 으로 로그인', 구글 태그 매니저 — 동의 창)은 일부러 넣지 않았다.
const AGENT_AD_HOSTS = [
  'doubleclick.net', 'googlesyndication.com', 'googleadservices.com', 'googletagservices.com',
  'adservice.google.com', 'google-analytics.com', 'amazon-adsystem.com', 'adnxs.com', 'rubiconproject.com',
  'pubmatic.com', 'openx.net', 'criteo.com', 'criteo.net', 'taboola.com', 'outbrain.com', 'casalemedia.com',
  'indexww.com', '3lift.com', 'sharethrough.com', 'teads.tv', 'yieldmo.com', 'adsrvr.org', 'bidswitch.net',
  'smartadserver.com', 'media.net', 'moatads.com', 'scorecardresearch.com', 'quantserve.com', 'krxd.net',
  'bluekai.com', 'adsafeprotected.com', 'doubleverify.com', 'rlcdn.com', 'demdex.net', 'chartbeat.com',
  'chartbeat.net', 'hotjar.com', 'mathtag.com', 'lijit.com', 'sonobi.com', 'gumgum.com', 'kargo.com',
  '33across.com', 'connatix.com', 'adform.net', 'seedtag.com', 'permutive.com', 'id5-sync.com',
  'mobon.net', 'dable.io', 'realclick.co.kr', 'adop.cc', 'veta.naver.com', 'display.ad.daum.net',
];
function blockAgentAds() {
  const { session } = require('electron');
  const urls = [];
  for (const h of AGENT_AD_HOSTS) urls.push('*://' + h + '/*', '*://*.' + h + '/*');
  for (const p of AGENT_PARTITIONS) {
    try {
      session.fromPartition(p).webRequest.onBeforeRequest({ urls }, (d, cb) => cb({ cancel: true }));
    } catch (e) { console.warn('[agent-ads] ' + p + ' 차단 설정 실패:', e && e.message); }
  }
}

// 웹 탭(<webview>) 안의 팝업·target=_blank 는 크롬처럼 **여는 쪽 브라우저의 새 페이지 탭**으로
// 연다(browser.js openBrowserPopup). 그 브라우저의 웹뷰가 아니면(AI 에이전트 브라우저 등) 새 MIVIS
// 탭으로, 메인 창이 없으면(세컨드 등) 예전처럼 같은 웹뷰로.
// 예전엔 늘 같은 웹뷰에 loadURL 해서 여는 쪽 페이지가 통째로 사라졌다. 실측 사례: VS Code 탭에서
// GitHub 로그인 → VS Code 가 기기 코드(XXXX-XXXX)를 띄우고 github.com/login/device 를 여는데,
// 그 페이지가 VS Code 를 덮어 버려 입력할 코드를 볼 수 없었다.
function webviewOpenWindow(contents, url) {
  if (!url || !/^https?:\/\//i.test(url)) return;
  const sameView = () => { try { contents.loadURL(url); } catch (e) { /* noop */ } };
  // AI 브라우저(agent_browser.js)의 새 탭 링크는 **같은 웹뷰**로 — 사용자의 MIVIS 브라우저 탭으로 새면
  // AI 는 그 탭을 조작할 수 없고, 거기서 한 로그인은 AI 프로필이 아니라 사용자 프로필에 남는다.
  if (isAgentWebContents(contents)) return sameView();
  if (!mainWin || mainWin.isDestroyed()) return sameView();
  const js = '(function (id, u) {'
    + 'if (typeof window.openBrowserPopup === "function" && window.openBrowserPopup(id, u)) return true;'
    + 'if (typeof window.openBrowserTab === "function") { window.openBrowserTab(u, "Browser"); return true; }'
    + 'return false; })(' + Number(contents.id) + ', ' + JSON.stringify(url) + ')';
  mainWin.webContents.executeJavaScript(js)
    .then((opened) => { if (!opened) sameView(); }).catch(sameView);
}

// 페이지 **안**에서 누른 크롬 단축키. 포커스가 웹뷰 안이면 키가 페이지로 가서 렌더러(browser.js)의
// keydown 이 못 받는다 — 여기서 가로채 browserShortcut 으로 보낸다. 표는 browser.js keyAction 과 같다.
// ⚠ VS Code 탭은 건드리지 않는다: Ctrl+W·F·Tab·P·R·D… 가 전부 VS Code 자신의 단축키다.
function browserShortcutAction(input) {
  const ctrl = input.control || input.meta, k = String(input.key || '').toLowerCase();
  if (ctrl && !input.alt) {
    if (k === 't') return 'newTab';
    if (k === 'w') return 'closeTab';
    if (k === 'tab') return input.shift ? 'prevTab' : 'nextTab';
    if (k === 'pagedown') return 'nextTab';
    if (k === 'pageup') return 'prevTab';
    if (k === 'l') return 'focusAddr';
    if (k === 'f') return 'find';
    if (k === 'r') return 'reload';
    if (k === 'd') return 'bookmark';
    if (k === 'p') return 'print';
    if (k === '=' || k === '+') return 'zoomIn';
    if (k === '-') return 'zoomOut';
    if (k === '0') return 'zoomReset';
    if (input.shift && k === 'b') return 'toggleBookmarkBar';
    if (/^[1-9]$/.test(k)) return 'tab' + k;
  }
  if (input.alt && !ctrl) {
    if (k === 'arrowleft') return 'back';
    if (k === 'arrowright') return 'forward';
    if (k === 'd') return 'focusAddr';
  }
  if (k === 'f5') return 'reload';
  if (k === 'f6') return 'focusAddr';
  if (k === 'f12') return 'devtools';
  return null;
}

function isVscodeWebContents(contents) {
  try { return !!(vscodeWeb && contents.getURL().startsWith(new URL(vscodeWeb.url).origin)); }
  catch (e) { return false; }
}

function webviewShortcut(contents, e, input) {
  if (input.type !== 'keyDown') return;
  const a = browserShortcutAction(input);
  if (!a || isVscodeWebContents(contents)) return;
  e.preventDefault();
  // 크롬 탭 줄이 없는 웹뷰(AI 에이전트 브라우저·YT Music)는 공통 동작만 그 웹뷰에 직접 한다.
  const fallback = () => {
    try {
      const nav = contents.navigationHistory;
      const z = contents.getZoomLevel();
      if (a === 'reload') contents.reload();
      else if (a === 'back' && nav.canGoBack()) nav.goBack();
      else if (a === 'forward' && nav.canGoForward()) nav.goForward();
      else if (a === 'zoomIn') contents.setZoomLevel(Math.min(5, z + 0.5));
      else if (a === 'zoomOut') contents.setZoomLevel(Math.max(-5, z - 0.5));
      else if (a === 'zoomReset') contents.setZoomLevel(0);
      else if (a === 'devtools') contents.openDevTools();
    } catch (err) { /* noop */ }
  };
  if (!mainWin || mainWin.isDestroyed()) return fallback();
  mainWin.webContents.executeJavaScript(
    '(typeof window.browserShortcut === "function") && window.browserShortcut('
      + Number(contents.id) + ', ' + JSON.stringify(a) + ')'
  ).then((done) => { if (!done) fallback(); }).catch(fallback);
}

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
    backgroundColor: '#15111F',   // tokens.css --bg (첫 페인트 플래시 방지)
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

  // ── 부팅 로딩 화면: '기동 준비' 단계 (MIVIS_로딩화면_요구사항설계서_v2.md §3.1) ──
  // 런처(run.py)는 창이 생기기 전에 끝나므로 로딩 화면에 아무것도 보내지 않는다.
  // 그 구간의 결과는 여기서 **직접 관측**하면 똑같다 — 새 채널(boot.json 등)을 만들지 않는다.
  // BDI_edu(:8000)는 일부러 보지 않는다: 외부 프로젝트이고 배포판에서 격리된다(§3.2.2).
  // `on` 이어야 한다(once 가 아니라) — 개발 중 자동 적용(hot)이 화면을 새로고침하면 로딩 화면이
  // 처음부터 다시 그려지는데, 이 'boot' 단계가 다시 오지 않으면 거기서 영영 멈춘다.
  win.webContents.on('did-finish-load', () => {
    const send = (ch, p) => { try { win.webContents.send(ch, p); } catch (e) { /* noop */ } };
    send('boot:log', { level: 'DEBUG', tag: 'boot',
      msg: `electron=${process.versions.electron} · node=${process.versions.node} · ${process.platform}` });
    let detail = '';
    try {
      const all = screen.getAllDisplays();
      const main = all[MAIN_DISPLAY] || all[0];
      detail = all.length + '개 모니터';
      if (main) {
        send('boot:log', { level: 'DEBUG', tag: 'boot',
          msg: `main=#${MAIN_DISPLAY} ${main.size.width}x${main.size.height} · second=#${SECOND_DISPLAY}` });
      }
    } catch (e) { /* noop */ }
    send('boot:log', { level: 'INFO', tag: 'boot',
      msg: '백엔드 기동 · ' + (PACKAGED ? '동봉 exe' : 'python backend.py') + ' → ws:' + WS_PORT });
    send('boot:step', { key: 'boot', state: 'ok', detail });
  });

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
    sendMain('win:focus', true);
  });
  // 렌더러의 document.hasFocus() 는 이 앱에서 못 믿는다 — 메인 창이 <webview> 브라우저 탭을
  // 품고 있어 포커스가 그 안이나 DevTools 에 있으면 최상위 document 는 false 를 돌려준다.
  // (사용자는 앱을 보고 있는데 '놓친 알림'이 뜬다.) 창 자체의 상태를 진실로 삼는다.
  ['blur', 'hide', 'minimize'].forEach((ev) => win.on(ev, () => sendMain('win:focus', false)));
  ['show', 'restore'].forEach((ev) => win.on(ev, () => sendMain('win:focus', win.isFocused())));

  if (SHOT) {
    // --shot-size=1920,1080 — D-1 목표 해상도에서 레이아웃을 검증하기 위해 창을 고정한다.
    // 창 생성 직후 한 번 잡고 **캡처 직전에 다시 잡는다** — ready-to-show 이후의 배치
    // 로직이 크기를 되돌리는 경우가 있어(실측) 한 번만으로는 보장되지 않는다.
    const ss = _argVal('--shot-size', '');
    const fixSize = () => {
      if (!ss) return false;
      const [sw, sh] = ss.split(',').map((n) => parseInt(n, 10));
      if (!sw || !sh) return false;
      const [cw, ch] = win.getContentSize();
      if (cw === sw && ch === sh) return false;
      win.setContentSize(sw, sh); win.center();
      return true;
    };
    fixSize();
    win.webContents.once('did-finish-load', () => {
      setTimeout(async () => {
        try {
          fs.mkdirSync(SHOT_DIR, { recursive: true });
          if (fixSize()) await new Promise((r) => setTimeout(r, 900));   // 되돌려졌으면 다시 잡고 재레이아웃 대기
          // --shot-js="setChatView('work')"        캡처 직전 상태를 만든다(뷰 전환·모드 진입 등)
          // --shot-js-file=PATH                    여러 줄 스크립트는 파일로 넘긴다
          //   Windows 에서 electron.cmd(배치 래퍼)를 거치면 줄바꿈·따옴표가 든 인자가
          //   깨져 "Script failed to execute" 가 난다. 긴 검증 스크립트는 파일 경로로.
          const jsFile = _argVal('--shot-js-file', '');
          let js = _argVal('--shot-js', '');
          if (jsFile) {
            try { js = fs.readFileSync(jsFile, 'utf8'); }
            catch (e) { console.error('SHOT_JS_READ_FAIL', e && e.message); }
          }
          if (js) {
            try { await win.webContents.executeJavaScript(js); }
            catch (e) { console.error('SHOT_JS_FAIL', e && e.message); }
            // 전환 애니메이션·비동기 로드가 끝날 시간. 스크립트가 setTimeout 으로
            // 결과를 채우는 경우 --shot-js-wait 으로 늘린다.
            await new Promise((r) => setTimeout(r, parseInt(_argVal('--shot-js-wait', '700'), 10) || 700));
          }
          const shots = [['main', win]];
          if (secondWin && !secondWin.isDestroyed()) shots.push(['second', secondWin]);
          for (const [name, w] of shots) {
            const img = await w.webContents.capturePage();
            const file = path.join(SHOT_DIR, name + '.png');
            fs.writeFileSync(file, img.toPNG());
            const sz = w.getContentSize();
            console.log(`SHOT ${name} ${sz[0]}x${sz[1]} -> ${file}`);
          }
          // DOM 계약 스모크 — 그림만 봐서는 '조용히 죽은 모듈'을 못 잡는다.
          // 재디자인 각 단계에서 탭 인프라·전역 함수·핵심 id 가 살아 있는지 확인한다.
          const smoke = await win.webContents.executeJavaScript(`(function(){
            var need = ['panes','shell-tabs','pane-shell','vn-stage','vn-char','chat-scroll',
                        'chat-area','input-area','chat-input','pane-settings','pane-bdi',
                        'pane-char-create','fs-grid','term-output','app-launcher',
                        'worldview-canvas','stage-tools','loading-screen'];
            var fns = ['activatePane','handleSend','setCharacter','addMivisMessage',
                       'startMivisStreaming','finishStreaming','setThinking','bdiUpdate',
                       'launchApp','handleSettings'];
            var r = { missingIds: need.filter(function(i){ return !document.getElementById(i); }),
                      missingFns: fns.filter(function(f){ return typeof window[f] !== 'function'; }),
                      tabs: document.querySelectorAll('#shell-tabs .shell-tab').length,
                      panes: document.querySelectorAll('#panes .pane').length,
                      activePane: (document.querySelector('#panes .pane.active')||{}).id || null,
                      bodyClass: document.body.className,
                      errors: (window.__shotErrors||[]) };
            var g = function(s){ var e=document.querySelector(s); if(!e) return null;
                                 var b=e.getBoundingClientRect();
                                 return Math.round(b.width)+'x'+Math.round(b.height); };
            r.geom = { bar:g('.bar'), lcol:g('.lcol'), stage:g('.stage'), main:g('.main'),
                       dock:g('.dock'), colTM:g('.col-tm'), colWG:g('.col-wg'),
                       chat:g('#chat-scroll'), char:g('#vn-char') };
            return r;
          })()`);
          fs.writeFileSync(path.join(SHOT_DIR, 'smoke.json'), JSON.stringify(smoke, null, 2));
          console.log('SMOKE ' + JSON.stringify(smoke));
        } catch (e) { console.error('SHOT_FAIL', e && e.message); }
        app.quit();
      }, SHOT_DELAY);
    });
  }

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

  // 설정(=env)이 저장된 창 위치보다 우선한다. 사용자가 설정에서 모니터를 바꿨는데
  // 예전에 창을 끌어다 놓은 기록이 이기면 "바꿔도 안 바뀐다" 가 된다.
  // env 가 없을 때만(개발자가 안 넘긴 경우) 저장값으로 되돌아간다.
  const envHas = process.env.MIVIS_SECOND_DISPLAY != null &&
                 String(process.env.MIVIS_SECOND_DISPLAY).trim() !== '';
  const idx = envHas ? SECOND_DISPLAY
                     : ((secondState.display != null) ? secondState.display : SECOND_DISPLAY);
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
    backgroundColor: '#15111F',   // tokens.css --bg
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
  // `on` — 개발 중 자동 적용(hot)이 세컨드도 새로고침하므로 매 로드마다 다시 밀어야 한다.
  secondWin.webContents.on('did-finish-load', () => {
    if (statsCache) sendSecond('second:stats', statsCache);
    // 메인이 이미 진입해 버린 뒤에 세컨드가 떴다면, 그 사실을 지금 알려 준다.
    if (mainIntroDone) sendSecond('second:main-ready', true);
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

// 메인 창이 살아 있는가 — **Python 을 거치지 않는다.**
// 예전엔 세컨드가 deviceList() 왕복으로 이걸 판정했는데, 그 경로는 메인 렌더러의 WS 를
// 타고 Python 까지 간다. 즉 '메인 창이 있나'를 묻고서 '백엔드가 떴나'를 재고 있었고,
// 백엔드 WS 가 수 초 걸리는 탓에 멀쩡한 실행에서 6초 타임아웃 → '메인 창을 찾을 수 없습니다'
// 라는 거짓 실패가 났다(실측). 물어야 할 것을 직접 묻는다 — 1ms 안에 답이 나온다.
ipcMain.handle('second:main-alive', () => !!(mainWin && !mainWin.isDestroyed()));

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

// ── 두 화면의 인트로를 같이 끝낸다 ─────────────────────────────────────────────
// 세컨드는 '연결만' 하므로 2.6초면 준비가 끝나지만 메인은 7~18초 걸린다. 그대로 두면
// 듀얼 모니터에서 한쪽만 먼저 살아난다. 메인이 진입하는 순간을 세컨드에 알린다.
// ⚠ 세컨드 창이 이 신호보다 **늦게** 뜰 수도 있다(메인이 빨리 부팅한 경우).
//   그래서 사실을 기억해 두었다가 창이 로드되면 다시 보낸다 — 안 그러면 영영 못 받는다.
let mainIntroDone = false;
ipcMain.on('second:main-ready', () => {
  mainIntroDone = true;
  sendSecond('second:main-ready', true);
});

// ── IPC-03 세컨드 → 메인 대화 컨텍스트 ──────────────────────────────────────
ipcMain.on('second:event', (e, payload) => {
  sendMain('second:device-event', payload);   // 메인 preload 가 WS 로 Python 에 전달
});

// ── 세컨드 창 제어 ──────────────────────────────────────────────────────────
ipcMain.on('second:pivot', (e, on) => saveSecondState({ pivot: !!on }));
ipcMain.on('second:save-state', (e, patch) => saveSecondState(patch));
ipcMain.handle('second:get-state', () => ({
  pivot: !!secondState.pivot,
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
// 설정 화면이 **실제 모니터 목록**을 받아 고를 수 있게 한다.
// 예전엔 렌더러가 저장값으로 옵션 개수를 지어내(Math.max(main+1, vis+1, 2)) 모니터가
// 3대여도 2개만 떴고, 이름도 '디스플레이 1/2' 뿐이라 어느 화면인지 알 수 없었다.
ipcMain.handle('api:list_displays', () => {
  try {
    const all = screen.getAllDisplays();
    const pri = screen.getPrimaryDisplay();
    return {
      ok: true,
      displays: all.map((d, i) => ({
        index: i,
        label: d.label || '',
        width: d.size.width,
        height: d.size.height,
        x: d.bounds.x,
        y: d.bounds.y,
        scale: d.scaleFactor,
        primary: d.id === pri.id,
      })),
    };
  } catch (e) {
    return { ok: false, displays: [], error: String(e && e.message || e) };
  }
});

// (api:get_map_client_id 는 2026-08-07 제거 — 네이버 지도 SDK 를 걷어내고 말풍선
//  지도를 Leaflet 으로 통일했다. 키를 돌려줄 이유가 없어졌다.)
['on_ready', 'on_voice_toggle', 'on_reset', 'on_open_bdi_debug',
 'on_open_settings', 'on_exit', 'on_toggle_view'].forEach(m => ipcMain.handle('api:' + m, () => {}));
ipcMain.handle('api:on_send_message', (e, text) => { console.log('send_chat_message:', text); });
// 빠른 도구의 '외부 앱' 타일(apps.js 에서 type 이 없는 항목) — id → 후보 실행 경로(있는 첫 것).
// ⚠ 렌더러는 **id 만** 보낸다. 경로를 렌더러에서 받으면 페이지 하나가 아무 exe 나 띄울 수 있다.
// (pywebview 백엔드의 같은 표: main/webview_gui.py _APPS. 예전엔 여기가 빈 처리기라
//  ok 만 돌려주고 아무것도 띄우지 않았다.)
// (VS Code 는 여기가 아니라 아래 api:vscode_web 으로 **탭 안에서** 연다.)
const EXTERNAL_APPS = {};

// 외부 실행 파일에 넘길 환경. VS Code 등 Electron 앱에 MIVIS 의 ELECTRON_* 를 물려주면
// 엉뚱하게 뜬다 — ELECTRON_RUN_AS_NODE 가 남아 있으면 창 없이 node 로 돈다.
function childEnv() {
  return Object.fromEntries(
    Object.entries(process.env).filter(([k]) => !k.toUpperCase().startsWith('ELECTRON_')));
}

ipcMain.handle('api:open_app', (e, id) => {
  const cands = EXTERNAL_APPS[String(id || '')];
  if (!cands) return { ok: false, error: '등록되지 않은 앱: ' + id };
  for (const p of cands) {
    try {
      if (p && fs.existsSync(p)) {
        spawn(p, [], { detached: true, stdio: 'ignore', env: childEnv() }).unref();
        return { ok: true, launched: p };
      }
    } catch (_) {}
  }
  return { ok: false, error: '실행 파일을 찾지 못했습니다: ' + id };
});

// ── VS Code 를 탭 안에서 — code serve-web ─────────────────────────────────────
// 데스크톱 VS Code 는 독립 네이티브 창이라 탭(<webview>)에 끼울 수 없다. 대신 VS Code 에
// 들어 있는 공식 웹 서버(code serve-web)를 이 PC 에 띄우고 인앱 브라우저 탭으로 연다.
// 로컬 파일·터미널을 그대로 쓰는 진짜 VS Code 다(확장은 ~/.vscode-server 에 따로 깔린다).
// ⚠ 127.0.0.1 에만 열고 실행마다 새 토큰을 붙인다. 토큰이 없으면 같은 PC 의 아무 웹페이지가
//   그 포트로 VS Code — 곧 터미널, 곧 임의 명령 — 를 쥘 수 있다. 실측: 토큰 없음·틀림 → 403.
// 첫 실행은 서버를 내려받는다(이 PC 실측 약 45초). 그동안 serve-web 이 "내려받는 중" 페이지를
// 주고 스스로 새로고침하므로, 포트가 열리기만 하면 탭을 바로 열어도 된다.
let vscodeWeb = null;            // { proc, url }
let vscodeWebStarting = null;    // 동시에 두 번 눌러도 서버는 하나

function vscodeCli() {
  const cands = [
    path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Microsoft VS Code', 'bin', 'code-tunnel.exe'),
    'C:\\Program Files\\Microsoft VS Code\\bin\\code-tunnel.exe',
  ];
  return cands.find((p) => p && fs.existsSync(p)) || null;
}

// 포트는 **고정을 먼저** 쓴다. VS Code 웹은 열어 둔 편집기·레이아웃을 브라우저 저장소에 두는데
// 그 저장소는 origin(=포트)마다 따로다 — 매번 무작위 포트면 켤 때마다 처음 상태로 돌아간다.
// 고정 포트가 이미 쓰이고 있을 때만 빈 포트로 물러선다.
const VSCODE_WEB_PORT = 18765;

function freePort(preferred) {
  const tryListen = (p) => new Promise((resolve, reject) => {
    const srv = require('net').createServer();
    srv.once('error', reject);
    srv.listen(p, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
  return tryListen(preferred).catch(() => tryListen(0));
}

function waitListening(port, ms) {
  const t0 = Date.now();
  return new Promise((resolve, reject) => {
    (function tryOnce() {
      const s = require('net').connect(port, '127.0.0.1');
      s.once('connect', () => { s.destroy(); resolve(); });
      s.once('error', () => {
        s.destroy();
        if (Date.now() - t0 > ms) reject(new Error('VS Code 서버가 ' + Math.round(ms / 1000) + '초 안에 뜨지 않았습니다'));
        else setTimeout(tryOnce, 250);
      });
    })();
  });
}

function killTree(pid) {
  // code-tunnel 은 실제 서버(node)를 자식으로 띄운다 — 트리째 끝내야 남지 않는다(실측).
  try { require('child_process').execSync('taskkill /PID ' + pid + ' /T /F', { timeout: 5000, stdio: 'ignore' }); }
  catch (e) {}
}

async function startVscodeWeb() {
  if (vscodeWeb && vscodeWeb.proc.exitCode === null) return vscodeWeb.url;
  const cli = vscodeCli();
  if (!cli) throw new Error('VS Code 가 설치돼 있지 않습니다 (bin\\code-tunnel.exe 없음)');
  const port = await freePort(VSCODE_WEB_PORT);
  const token = require('crypto').randomBytes(24).toString('hex');
  const proc = spawn(cli, ['serve-web', '--host', '127.0.0.1', '--port', String(port),
                           '--connection-token', token, '--accept-server-license-terms'],
                     { env: childEnv(), windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  // 서버가 시작 줄에 토큰 붙은 주소를 찍는다 — 로그에는 가려서 남긴다.
  const log = (d) => String(d).split(/\r?\n/).forEach((l) => {
    if (l.trim()) console.log('[vscode-web]', l.split(token).join('***'));
  });
  proc.stdout.on('data', log);
  proc.stderr.on('data', log);
  proc.on('exit', (code) => {
    console.log('[vscode-web] 종료 code=' + code);
    if (vscodeWeb && vscodeWeb.proc === proc) vscodeWeb = null;
  });
  try { await waitListening(port, 30000); }
  catch (e) { killTree(proc.pid); throw e; }
  const origin = 'http://127.0.0.1:' + port;
  await forceVscodeEnglish(origin);
  vscodeWeb = { proc, url: origin + '/?tkn=' + token };
  return vscodeWeb.url;
}

// 표시 언어를 영어로 고정한다. serve-web 은 매번 **최신** 서버(1.143)를 받는데, 마켓의 한국어
// 언어팩은 1.131 에 멈춰 있다. 버전이 어긋나면 번역 문자열 번호가 밀려 엉뚱한 문구가 엉뚱한
// 자리에 붙는다(실측: 검색창에 "경고 알림 아이콘에 사용되는 색입니다", 상태바 "Checks failed").
// 언어팩이 깔리면 VS Code 가 vscode.nls.locale=ko 쿠키를 남기고, 서버는 그 쿠키로 언어를 고른다
// — ko 면 깨지고 en 이면 정상인 것을 같은 서버·같은 언어팩으로 대조해 확인했다.
// 맞는 한국어 언어팩이 나오면 이 함수만 빼면 된다.
async function forceVscodeEnglish(origin) {
  try {
    const { session } = require('electron');
    await session.fromPartition('persist:mivis-browser').cookies.set({
      url: origin, name: 'vscode.nls.locale', value: 'en',
      expirationDate: Math.floor(Date.now() / 1000) + 365 * 24 * 3600,
    });
  } catch (e) { console.warn('[vscode-web] 언어 쿠키 설정 실패:', e && e.message); }
}

function stopVscodeWeb() {
  if (!vscodeWeb) return;
  const pid = vscodeWeb.proc.pid;
  vscodeWeb = null;
  killTree(pid);
}

ipcMain.handle('api:vscode_web', async () => {
  try {
    if (!vscodeWebStarting) {
      vscodeWebStarting = startVscodeWeb().finally(() => { vscodeWebStarting = null; });
    }
    return { ok: true, url: await vscodeWebStarting };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
});
app.on('before-quit', stopVscodeWeb);

// AI 브라우저의 로그인·쿠키를 지운다(agent_browser.js '로그인 지우기', 설정 → AI 웹 작업).
// 사용자의 MIVIS 브라우저(persist:mivis-browser)는 건드리지 않는다.
ipcMain.handle('api:agent_login_clear', async () => {
  try {
    const { session } = require('electron');
    for (const p of AGENT_PARTITIONS) {
      const s = session.fromPartition(p);
      await s.clearStorageData();
      await s.clearCache();
      await s.clearAuthCache();
    }
    return { ok: true };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
});
ipcMain.handle('api:open_url_external', (e, url) => {
  const u = String(url || '').trim();
  if (!u) return { ok: false, error: 'empty url' };
  // http(s) 만 — 그리고 셸을 거치지 않는다. 예전 폴백 `cmd /c start "" <url>` 은 URL 의 & 뒤를 **명령으로 실행**했다
  // (예: ?a&\\evil\s\x.exe — echo 로 실측). 정상 URL 의 &t=10 도 잘렸고, 리눅스엔 cmd 가 없어 예외가 났다.
  let parsed = null;
  try { parsed = new URL(u); } catch (_) { parsed = null; }
  if (!parsed || !/^https?:$/.test(parsed.protocol)) return { ok: false, error: 'http(s) 주소만 열 수 있습니다' };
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
  // 기본 브라우저로 — Electron 이 OS 에 직접 넘긴다(셸 해석 없음, 리눅스·사용자별 설치 Chrome·Edge 도 된다).
  return require('electron').shell.openExternal(parsed.href)
    .then(() => ({ ok: true }))
    .catch((e2) => ({ ok: false, error: String((e2 && e2.message) || e2) }));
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
      let isDir = false, size = 0, mtime = 0;
      try { const st = fs.statSync(full); isDir = st.isDirectory(); size = isDir ? 0 : st.size; mtime = st.mtimeMs; }
      catch (_) { continue; }
      entries.push({ name, path: full, is_dir: isDir, size, mtime });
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
    // UTF-8 이 아니면 편집기로 열지 않는다 — 'utf8' 로 그냥 읽으면 깨진 글자(U+FFFD)로 바뀐 내용이 열리고,
    // Ctrl+S 한 번에 원본(cp949 .txt · .hwp · .docx …)이 되돌릴 수 없게 덮였다. pywebview 판에 있던 거절이 이식 때 빠졌다.
    let content;
    try { content = new TextDecoder('utf-8', { fatal: true }).decode(fs.readFileSync(p)); }
    catch (_) { return { ok: false, error: 'UTF-8 텍스트 파일이 아니어서 편집기로 열 수 없습니다(저장하면 원본이 깨집니다).' }; }
    return { ok: true, path: p, name: path.basename(p), content, size: st.size };
  } catch (err) { return { ok: false, error: String(err) }; }
});
ipcMain.handle('api:fs_save', (e, p, content) => {
  try { fs.writeFileSync(p, content, 'utf8'); return { ok: true, path: p, size: Buffer.byteLength(content) }; }
  catch (err) { return { ok: false, error: String(err) }; }
});

// 파일 관리 — 이름 바꾸기·새 폴더·새 메모·복사·이동·휴지통·자리(fs_ops.js). 사람이 화면에서 누르는 것이다
// (AI 도구가 아니다 — AI 는 여전히 지우거나 옮기지 못한다). 지우기는 휴지통으로만. MIVIS 폴더 자체는 다루지 않는다.
const fsOps = require('./fs_ops');
const FS_GUARD = [PROJECT_ROOT];
ipcMain.handle('api:fs_rename', (e, p, name) => fsOps.rename(p, name, FS_GUARD));
ipcMain.handle('api:fs_mkdir', (e, dir, name) => fsOps.mkdir(dir, name));
ipcMain.handle('api:fs_new_file', (e, dir, name) => fsOps.newFile(dir, name));
ipcMain.handle('api:fs_copy', (e, src, dir) => fsOps.copy(src, dir));
ipcMain.handle('api:fs_move', (e, src, dir) => fsOps.move(src, dir, FS_GUARD));
ipcMain.handle('api:fs_trash', (e, p) => fsOps.trash(p, (x) => require('electron').shell.trashItem(x), FS_GUARD));
ipcMain.handle('api:fs_places', () => fsOps.places((k) => app.getPath(k)));

// 기기 조작 — 배터리·밝기·시스템 음량·Wi-Fi·블루투스·전원(device_control.js). 덱엔 OS 설정을 열 길이 없다.
// 사람이 빠른 메뉴·설정에서 누르는 것(AI 도구 아님). 전원은 화면의 확인 상자를 거친 것만(confirm:true).
// 윈도우 음량 조절용 작은 DLL 을 APP_STATE_DIR 에 한 번 빌드해 둔다(매번 컴파일하면 1초+).
const deviceCtl = require('./device_control');
const DEVICE_OPTS = { dllDir: APP_STATE_DIR };
try { fs.mkdirSync(APP_STATE_DIR, { recursive: true }); } catch (_) { /* noop */ }
ipcMain.handle('api:device_status', () => deviceCtl.status(DEVICE_OPTS));
ipcMain.handle('api:device_command', (e, action, args) => deviceCtl.command(String(action || ''), args || {}, DEVICE_OPTS));

// 부팅 로그 저장 폴더 (%APPDATA%/MIVIS/logs). 렌더러는 경로를 모르고 mkdir 도 못 한다 —
// 여기서 만들어 두고 경로만 돌려준다. 그 다음 쓰기는 위 fs_save 가 한다.
ipcMain.handle('api:boot_log_dir', () => {
  try {
    const dir = path.join(APP_STATE_DIR, 'logs');
    fs.mkdirSync(dir, { recursive: true });
    return dir;
  } catch (err) { return null; }
});

// 건강 데이터 가져오기 — 폴더 하나 또는 파일 하나를 고른다.
// Tk 를 쓰는 pick_folder(webview_gui.py)와 달리 여기는 Node dialog 다. 사람이 다이얼로그를
// 붙잡고 있어도 ipcRenderer.invoke 에는 타임아웃이 없어서, pick_folder 가 브리지 15초
// 타임아웃과 싸우느라 LONG_METHODS 예외까지 만들어야 했던 문제를 구조적으로 피한다.
// Windows 다이얼로그는 openFile 과 openDirectory 를 **동시에 못 켠다** — 그래서 mode 로
// 나눠 받고 화면에도 버튼이 둘이다.
ipcMain.handle('api:pick_path', async (e, opts) => {
  const o = opts || {};
  try {
    const parent = mainWin && !mainWin.isDestroyed() ? mainWin : null;   // 키오스크 위에 모달로
    const args = {
      title: o.title || '가져올 항목 선택',
      properties: (o.mode === 'dir') ? ['openDirectory'] : ['openFile'],
    };
    if (o.defaultPath) args.defaultPath = o.defaultPath;
    if (o.mode !== 'dir') {
      args.filters = [{ name: '건강 데이터', extensions: ['zip', 'csv', 'db', 'sqlite'] },
                      { name: '모든 파일', extensions: ['*'] }];
    }
    const r = parent ? await dialog.showOpenDialog(parent, args)
                     : await dialog.showOpenDialog(args);
    // 취소는 오류가 아니다. 빈 경로로 돌려주고 화면은 아무 말도 하지 않는다.
    if (r.canceled || !r.filePaths || !r.filePaths.length) return { ok: true, path: '' };
    return { ok: true, path: r.filePaths[0] };
  } catch (err) {
    return { ok: false, error: String(err), path: '' };
  }
});

// 시스템 모니터 — PANEL(CPU/메모리/프로세스/네트워크) 실시간 값.
// IPC-01: 수집은 startSampler() 하나뿐이다. 여기서는 캐시만 돌려준다 — 메인 UI 의
// sysmon.js 가 2.5초마다 불러도 systeminformation 이 다시 돌지 않는다(중복 폴링 금지).
ipcMain.handle('api:sys_stats', () => statsCache || { ok: false, error: 'not sampled yet' });

// ── OS 알림 (FR-NTF-06) ──────────────────────────────────────────────────
// 창이 비활성일 때만 띄운다. 판단은 **메인 프로세스에서** 한다 — 렌더러의
// document.hasFocus() 는 DevTools 가 열려 있거나 다른 창이 위에 있을 때 실제 창 상태와
// 어긋난다. 클릭하면 창을 앞으로 가져온다(놓친 응답을 보러 온 것이므로).
ipcMain.handle('api:os_notify', (e, title, body) => {
  try {
    if (!Notification.isSupported()) return { ok: false, error: 'unsupported' };
    const focused = !!(mainWin && !mainWin.isDestroyed() && mainWin.isFocused());
    if (focused) return { ok: true, skipped: 'focused' };
    const n = new Notification({ title: String(title || 'MIVIS'), body: String(body || ''), silent: false });
    n.on('click', () => {
      if (!mainWin || mainWin.isDestroyed()) return;
      if (mainWin.isMinimized()) mainWin.restore();
      mainWin.show(); mainWin.focus();
    });
    n.show();
    return { ok: true };
  } catch (err) {
    return { ok: false, error: err && err.message };
  }
});

// 콘솔 — Node child_process(PowerShell) 로 직접
ipcMain.handle('api:term_init', () => ({ ok: true, cwd: PROJECT_ROOT }));
// ── 콘솔(PowerShell) ──
// 사용자 값(작업 폴더·자동완성 줄)은 **스크립트 글자에 끼우지 않고 환경변수로** 넘긴다. 예전엔 ASCII ' 만 두 배로
// 이스케이프했는데 PowerShell 은 ’ ‘ ‚ ‛ 도 따옴표로 읽어서, 이름에 ’ 가 든 폴더에선 모든 명령이 파스 오류가 났고
// x’;calc;’ 같은 폴더·붙여넣은 줄에서는 Tab(자동완성)만 눌러도 그 안의 명령이 실행됐다(실측).
// 명령은 -EncodedCommand 로 — 명령줄 인용에서 큰따옴표가 깨지지 않게. 그러면 stderr 가 CLIXML 로 와서 decodeClixml 로 푼다.
function decodeClixml(s) {
  const t = String(s || '');
  if (!/^#< CLIXML/.test(t)) return t;
  const unx = (x) => x.replace(/_x([0-9A-Fa-f]{4})_/g, (m, h) => String.fromCharCode(parseInt(h, 16)))
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&');
  return (t.match(/<S S="Error">[\s\S]*?<\/S>/g) || [])
    .map((m) => unx(m.replace(/^<S S="Error">/, '').replace(/<\/S>$/, ''))).join('').replace(/\s+$/, '');
}
const TERM_TIMEOUT_MS = 60000;
ipcMain.handle('api:term_run', (e, command, cwd) => new Promise((resolve) => {
  const base = (cwd && fs.existsSync(cwd)) ? cwd : PROJECT_ROOT;
  // 표식은 **줄을 바꿔** 붙인다 — 같은 줄이면 `cd D:\x  # 메모` 의 주석이 표식까지 먹어 작업 폴더가 안 바뀌었다.
  const ps = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; "
    + "$ErrorActionPreference='Continue'; Set-Location -LiteralPath $env:MIVIS_TERM_CWD\n"
    + String(command == null ? '' : command) + "\n"
    + "Write-Output ('<<<JVCWD>>>' + (Get-Location).Path)";
  let timedOut = false, killer = null;
  const cp = execFile('powershell', ['-NoProfile', '-NonInteractive', '-EncodedCommand',
    Buffer.from(ps, 'utf16le').toString('base64')],
    { encoding: 'utf8', maxBuffer: 10 * 1024 * 1024, windowsHide: true,
      env: Object.assign({}, process.env, { MIVIS_TERM_CWD: base }) },
    (err, stdout, stderr) => {
      clearTimeout(killer);
      if (err && err.code === 'ENOENT') {
        resolve({ ok: true, cwd: base, output: 'PowerShell 이 없는 기기입니다 — 이 콘솔은 아직 윈도우 전용입니다.' });
        return;
      }
      let out = stdout || '', newCwd = base;
      const idx = out.lastIndexOf('<<<JVCWD>>>');
      if (idx !== -1) {
        const tail = out.slice(idx + 11).trim();
        if (tail) newCwd = tail.split(/\r?\n/)[0].trim();
        out = out.slice(0, idx).replace(/\r?\n+$/, '');
      }
      const errText = decodeClixml(stderr).trim();
      if (errText) out += (out ? '\n' : '') + errText;
      // 실패를 '정상 출력'으로 감추지 않는다 — 잘린 출력이 다 된 것처럼 보였다.
      if (timedOut) out += (out ? '\n' : '') + '[' + (TERM_TIMEOUT_MS / 1000) + '초 안에 끝나지 않아 멈췄습니다 — 그 명령이 띄운 프로그램까지 정리했습니다]';
      else if (err && /maxBuffer/i.test(String(err.message || ''))) out += '\n[출력이 너무 길어 뒤를 잘랐습니다]';
      resolve({ ok: true, cwd: newCwd, output: out });
    });
  // 시간 초과는 직접 — execFile 의 timeout 은 powershell.exe 만 죽여서 그 명령이 띄운 손자 프로세스
  // (python -m http.server, npm run dev …)가 포트를 쥔 채 고아로 남았다. 트리째 끈다.
  killer = setTimeout(() => {
    timedOut = true;
    try { spawn('taskkill', ['/PID', String(cp.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' }); }
    catch (_) { try { cp.kill(); } catch (_2) { /* noop */ } }
  }, TERM_TIMEOUT_MS);
}));

// 콘솔 Tab 자동완성 — PowerShell CommandCompletion (경로/cmdlet/파라미터). 줄·폴더는 환경변수로(위 주석).
ipcMain.handle('api:term_complete', (e, line, cwd) => new Promise((resolve) => {
  const base = (cwd && fs.existsSync(cwd)) ? cwd : PROJECT_ROOT;
  const ps = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
    + "Set-Location -LiteralPath $env:MIVIS_TERM_CWD; "
    + "$l=[string]$env:MIVIS_TERM_LINE; "
    + "$r=[System.Management.Automation.CommandCompletion]::CompleteInput($l,$l.Length,$null); "
    + "$m=@($r.CompletionMatches | ForEach-Object { $_.CompletionText }); "
    + "(@{ ri=$r.ReplacementIndex; rl=$r.ReplacementLength; matches=$m } | ConvertTo-Json -Compress)";
  execFile('powershell', ['-NoProfile', '-NonInteractive', '-Command', ps],
    { timeout: 8000, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024, windowsHide: true,
      env: Object.assign({}, process.env, { MIVIS_TERM_CWD: base, MIVIS_TERM_LINE: String(line == null ? '' : line) }) },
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
  blockAgentAds();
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
  if (!SECOND_ONLY) startHotReload();   // 개발 중 자동 적용 (배포판·MIVIS_HOT=0 이면 안 켠다)
});

// ── 개발 중 자동 적용(hot reload) ───────────────────────────────────────────
// 코드를 고칠 때마다 앱 전체(TTS 서버·BDI_edu 까지)를 껐다 켜지 않게 한다. 바뀐 것에 따라:
//   · .css                    → 스타일시트만 갈아 끼운다(새로고침 없음 — 화면 상태 그대로)
//   · .py / .js / .html       → 백엔드 재기동 + 화면 새로고침. Electron 창·TTS 서버·BDI_edu 는
//     그대로라 전체 재시작보다 훨씬 빠르다(TTS 웜업 5초·서버 기동이 빠진다).
//     ⚠ 화면만 새로고침하면 안 된다 — 대화 복원과 부팅 단계는 백엔드가 **기동 때 한 번만**
//       보내서, 빈 대화창이나 로딩 화면에서 멈춘다. 둘을 같이 새로 시작하면 평소 기동과 같은 길이다.
//   · electron_poc 의 main.js · preload*.js → 메인 프로세스 코드라 실행 중에 갈아 끼울 수 없다.
//     알림만 띄운다(이것만은 앱을 다시 켜야 한다).
// 배포판(PACKAGED)에서는 켜지 않는다. 끄려면 MIVIS_HOT=0.
const HOT = !PACKAGED && process.env.MIVIS_HOT !== '0';
// 앱이 **스스로 쓰는** 파일은 보지 않는다 — 안 그러면 캐릭터 저장 한 번에 앱이 재기동한다.
const HOT_IGNORE = /[\\/](__pycache__|node_modules|characters|vendor|_shots)[\\/]|\.(pyc|tmp|mivis-tmp)$|~$/i;
const HOT_CODE = /\.(py|js|html|css)$/i;
const ELECTRON_MAIN = new Set(['main.js', 'preload.js', 'preload_second.js']);

function startHotReload() {
  if (!HOT) return;
  const pending = new Set();
  let timer = null;
  const watch = (dir, recursive) => {
    try {
      fs.watch(dir, { recursive }, (ev, file) => {
        if (!file) return;
        const full = path.join(dir, String(file));
        if (HOT_IGNORE.test(full) || !HOT_CODE.test(full)) return;
        pending.add(full);
        // 저장 한 번에 이벤트가 여러 번 온다(에디터의 임시 파일·두 번 쓰기). 모아서 한 번에.
        clearTimeout(timer);
        timer = setTimeout(() => { const f = [...pending]; pending.clear(); hotApply(f); }, 400);
      });
      return true;
    } catch (e) { console.warn('[hot] 감시 실패:', dir, e.message); return false; }
  };
  if (watch(path.join(REPO, 'main'), true)) {
    watch(__dirname, false);
    console.log('[hot] 개발 중 자동 적용 켜짐 — main/ · electron_poc/ 감시 (끄려면 MIVIS_HOT=0)');
  }
}

let hotBusy = false, hotAgain = null;
async function hotApply(files) {
  if (hotBusy) { hotAgain = (hotAgain || []).concat(files); return; }
  hotBusy = true;
  try {
    const rel = files.map((f) => path.relative(REPO, f).replace(/\\/g, '/'));
    const mainProc = rel.filter((r) => r.startsWith('electron_poc/') && ELECTRON_MAIN.has(path.basename(r)));
    const css = rel.filter((r) => /\.css$/i.test(r));
    const rest = rel.filter((r) => !mainProc.includes(r) && !css.includes(r));

    if (mainProc.length) {
      hotNotify('warn', '앱 재시작 필요', mainProc.join(', ') + ' — Electron 메인 코드는 실행 중에 바꿀 수 없습니다');
    }
    let cssMissed = false;
    if (css.length) {
      const names = css.map((r) => path.basename(r));
      const n = await hotSwapCss(mainWin, names) + await hotSwapCss(secondWin, names);
      console.log('[hot] CSS 교체:', names.join(', '), '(' + n + '곳)');
      cssMissed = n === 0;           // 링크로 안 걸린 CSS(@import 등) — 새로 시작해야 보인다
    }
    if (rest.length || cssMissed) {
      console.log('[hot] 백엔드 재기동 + 화면 새로고침:', (rest.length ? rest : css).join(', '));
      stopBackend();
      startBackend();               // 포트를 쥔 옛 프로세스는 startBackend 가 치운다
      mainIntroDone = false;        // 메인 인트로가 다시 돈다 — 세컨드가 먼저 끝나 버리지 않게
      for (const w of [mainWin, secondWin]) {
        try { if (w && !w.isDestroyed()) w.webContents.reloadIgnoringCache(); } catch (e) { /* noop */ }
      }
    }
  } finally {
    hotBusy = false;
    if (hotAgain) { const f = hotAgain; hotAgain = null; hotApply(f); }
  }
}

function hotSwapCss(win, names) {
  if (!win || win.isDestroyed()) return Promise.resolve(0);
  const js = '(' + function (names) {
    var n = 0;
    document.querySelectorAll('link[rel="stylesheet"]').forEach(function (l) {
      var href = (l.getAttribute('href') || '').split('?')[0];
      if (names.indexOf(href.split('/').pop()) >= 0) { l.href = href + '?hot=' + Date.now(); n++; }
    });
    return n;
  }.toString() + ')(' + JSON.stringify(names) + ')';
  return win.webContents.executeJavaScript(js).catch(() => 0);
}

function hotNotify(level, title, sub) {
  console.log('[hot]', title, '—', sub);
  try {
    if (mainWin && !mainWin.isDestroyed()) {
      mainWin.webContents.executeJavaScript(
        'window.MivisNotify && window.MivisNotify(' + [level, title, sub].map((s) => JSON.stringify(s)).join(',') + ')'
      ).catch(() => {});
    }
  } catch (e) { /* noop */ }
}
app.on('window-all-closed', () => { stopBackend(); app.quit(); });
app.on('before-quit', stopBackend);
