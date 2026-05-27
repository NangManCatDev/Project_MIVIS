// [PoC step-2] 우리 진짜 index.html 을 Electron 에 띄우고, window.pywebview.api 를
// IPC→Node 로 제공해 파일탐색/콘솔이 실제 동작하는지 검증.
const { app, BrowserWindow, ipcMain } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { execFile, spawn } = require('child_process');

const PROBE = process.argv.includes('--probe');
const WINDOWED = PROBE || process.argv.includes('--windowed');   // 그 외엔 풀스크린(키오스크)
const REPO = path.resolve(__dirname, '..');
const STATIC = path.join(REPO, 'main', 'static');
const PROJECT_ROOT = REPO;
const WS_PORT = 8137;

let mainWin = null;

// ── Python 백엔드(WebSocket) 기동 — 채팅/음성/LLM 담당 ──
let pyProc = null;
function startBackend() {
  try {
    const env = Object.assign({}, process.env);
    delete env.ELECTRON_RUN_AS_NODE;   // 자식 python 에 영향 없도록(안전)
    pyProc = spawn('python', [path.join(__dirname, 'backend.py'), String(WS_PORT)],
      { cwd: REPO, env });
    pyProc.stdout.on('data', (d) => console.log('[py]', String(d).trim()));
    pyProc.stderr.on('data', (d) => console.error('[py-err]', String(d).trim()));
    pyProc.on('exit', (code) => console.log('[py] exited', code));
  } catch (e) { console.error('backend spawn fail', e); }
}
function stopBackend() { if (pyProc) { try { pyProc.kill(); } catch (e) {} pyProc = null; } }

app.on('render-process-gone', (e, wc, d) => console.error('[render-process-gone]', d));
app.on('child-process-gone', (e, d) => console.error('[child-process-gone]', d));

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
    if (st.size > 2 * 1024 * 1024) return { ok: false, error: '2MB 초과' };
    return { ok: true, path: p, name: path.basename(p), content: fs.readFileSync(p, 'utf8'), size: st.size };
  } catch (err) { return { ok: false, error: String(err) }; }
});
ipcMain.handle('api:fs_save', (e, p, content) => {
  try { fs.writeFileSync(p, content, 'utf8'); return { ok: true, path: p, size: Buffer.byteLength(content) }; }
  catch (err) { return { ok: false, error: String(err) }; }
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
