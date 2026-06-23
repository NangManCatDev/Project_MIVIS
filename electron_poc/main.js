// [PoC step-2] 우리 진짜 index.html 을 Electron 에 띄우고, window.pywebview.api 를
// IPC→Node 로 제공해 파일탐색/콘솔이 실제 동작하는지 검증.
const { app, BrowserWindow, ipcMain } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { execFile, spawn } = require('child_process');
const si = require('systeminformation');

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

// ── dev / packaged 경로 분기 ──────────────────────────────────────────────
// dev: electron_poc/ 에서 실행, REPO = 프로젝트 루트(__dirname/..). static/config 는 REPO 기준.
// packaged: electron-builder 가 main.js·preload·static 을 app(asar) 에, Python 백엔드를
//   extraResources(resources/backend/JarvisBackend/) 에 동봉.
//   - STATIC: 동봉된 static (files 에 ../main/static 을 main/static 으로 넣음 → __dirname/main/static)
//   - 백엔드: resources/backend/JarvisBackend/JarvisBackend.exe (spawn)
//   - config.json: 백엔드 exe 폴더(backend dir)에서 backend.py 가 로드 → 그쪽 기준.
//
// 주의: app.isPackaged 는 모듈 로드 시점에 쓰지 않는다 — run.py 가 ELECTRON_RUN_AS_NODE
// 로 electron 을 띄우는 경로/일부 상황에서 require('electron') 의 app 이 undefined 라
// 'Cannot read properties of undefined' 로 죽는다. 대신 __dirname 에 app.asar 가 들어있는지로
// packaged 를 판별한다(패키징되면 main.js 는 .../resources/app.asar/ 안에서 로드됨).
const PACKAGED = __dirname.includes('app.asar') || /[\\/]resources[\\/]app([\\/]|$)/.test(__dirname);
const BACKEND_DIR = PACKAGED
  ? path.join(process.resourcesPath, 'backend', 'JarvisBackend')
  : __dirname;   // dev: backend.py 가 electron_poc/ 에 있음
const REPO = PACKAGED ? BACKEND_DIR : path.resolve(__dirname, '..');
const STATIC = PACKAGED ? path.join(__dirname, 'main', 'static')
                        : path.join(REPO, 'main', 'static');
const PROJECT_ROOT = REPO;
const WS_PORT = 8137;
const FS_MAX_EDIT_BYTES = 10 * 1024 * 1024;   // 편집기로 열 수 있는 최대 파일 크기(10MB)

// ── TTS 팩(고품질 음성) 감지 ──────────────────────────────────────────────
// 팩 = backend.py 를 돌릴 수 있는 완전한 Python 환경(JavisTTS/: python/ + GPT-SoVITS +
// TTS_Models + main + backend.py). 있으면 그 python 으로 backend 를 실행해 GPT-SoVITS TTS 가
// 동작한다. 위치 우선순위: config.tts.pack_dir → 기본위치(packaged: resources/tts/JavisTTS,
// dev: REPO/dist_tts/JavisTTS). 없으면 경량 backend(pyttsx3)로 폴백.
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
  candidates.push(PACKAGED ? path.join(process.resourcesPath, 'tts', 'JavisTTS')
                           : path.join(REPO, 'dist_tts', 'JavisTTS'));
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
      const exe = path.join(BACKEND_DIR, 'JarvisBackend.exe');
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
// JARVIS UI 전체를 덮어버리는 것을 막는다. 새 창은 항상 거부하고, 진짜 http(s) URL 이면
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

function createWindow() {
  const win = new BrowserWindow({
    width: 1500, height: 900, backgroundColor: '#030C12',
    fullscreen: !WINDOWED,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: false,   // PoC 단순화: preload 가 page window 에 직접 shim 주입
      nodeIntegration: false,
      webviewTag: true,
    },
  });
  mainWin = win;
  win.loadFile(path.join(STATIC, 'index.html'));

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

// 시스템 모니터 — PANEL(CPU/메모리/프로세스/네트워크) 실시간 값
ipcMain.handle('api:sys_stats', async () => {
  try {
    const [load, mem, net, procs, ping] = await Promise.all([
      si.currentLoad(),
      si.mem(),
      si.networkStats(),
      si.processes(),
      si.inetLatency().catch(() => null),
    ]);
    const nif = (Array.isArray(net) && net[0]) || {};
    const ipinfo = primaryIPv4();
    const top = (procs && procs.list ? procs.list.slice() : [])
      .filter((p) => !/^(System Idle Process|Idle)$/i.test(String(p.name || '').trim()))
      .sort((a, b) => (b.cpu || 0) - (a.cpu || 0))
      .slice(0, 5)
      .map((p) => ({
        name: String(p.name || '').replace(/\.exe$/i, ''),
        cpu: Math.round((p.cpu || 0) * 10) / 10,
        mem: Math.round((p.mem || 0) * 10) / 10,
      }));
    return {
      ok: true,
      cpu: Math.round((load.currentLoad || 0) * 10) / 10,
      memUsed: (mem.total || 0) - (mem.available || 0),
      memTotal: mem.total || 0,
      netUp: nif.tx_sec || 0,
      netDown: nif.rx_sec || 0,
      ping: (ping != null && ping > 0) ? Math.round(ping) : null,
      ipv4: ipinfo.ip,
      iface: ipinfo.iface,
      uptime: os.uptime(),
      node: os.hostname(),
      platform: process.platform,
      procs: top,
    };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
});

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

// 렌더러(WS의 jarvisExit/Hide/Show) → 창 제어
ipcMain.on('jarvis-exit', () => { stopBackend(); app.quit(); });
ipcMain.on('jarvis-hide', () => { if (mainWin) mainWin.minimize(); });
ipcMain.on('jarvis-show', () => { if (mainWin) { mainWin.restore(); mainWin.show(); } });

app.whenReady().then(() => {
  // 임베드 표시(Electron/앱 토큰)를 UA 에서 제거 → 구글 로그인 등 호환성↑ (순수 Chrome UA 처럼)
  try {
    app.userAgentFallback = app.userAgentFallback
      .replace(/ Electron\/[\d.]+/, '')
      .replace(/ jarvis-electron-poc\/[\d.]+/i, '');
  } catch (e) { /* noop */ }
  startBackend();
  createWindow();
});
app.on('window-all-closed', () => { stopBackend(); app.quit(); });
app.on('before-quit', stopBackend);
