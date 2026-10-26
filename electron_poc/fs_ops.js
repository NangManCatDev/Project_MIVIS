// 파일 관리 — 이름 바꾸기·새 폴더·새 메모·복사·이동·휴지통·자리(드라이브) 목록.
//
// 사람이 화면(파일 탭·하단 파일 패널)에서 누르는 동작이다. AI 도구가 아니다 — AI 는 여전히
// 지우거나 옮기지 못한다(agent_tools 원칙: '실행·삭제는 함수 부재로 금지'). 이 모듈은 Python 백엔드가
// 아니라 Electron 메인에 있다: 파일은 **화면이 도는 기계(덱)** 의 것이다. 백엔드가 서버로 가도 그대로다.
//
// 지우기는 휴지통으로만 보낸다(shell.trashItem — 윈도우 휴지통 · 리눅스 Trash). 되살릴 수 있어야 한다.
// 드라이브 루트·홈 폴더 자체·MIVIS 폴더 자체는 옮기거나 지우거나 이름을 바꾸지 않는다.
//
// 모든 함수는 { ok:true, … } 또는 { ok:false, error:'사람이 읽을 문장' } 을 돌려준다(던지지 않는다).
'use strict';
const fs = require('fs');
const path = require('path');
const os = require('os');

// 윈도우 금지 문자 + 제어문자. 리눅스는 / 와 NUL 만 막지만, 덱과 PC 사이로 옮겨도 깨지지 않게 같은 규칙을 쓴다.
const BAD_CHARS = /[<>:"/\\|?*\x00-\x1f]/;
const RESERVED = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i;

function checkName(name) {
  const n = String(name == null ? '' : name).trim();
  if (!n) return '이름이 비어 있습니다';
  if (n === '.' || n === '..') return '쓸 수 없는 이름입니다';
  if (BAD_CHARS.test(n)) return '이름에 쓸 수 없는 글자가 있습니다 ( \\ / : * ? " < > | )';
  if (RESERVED.test(n)) return '윈도우가 따로 쓰는 이름이라 쓸 수 없습니다';
  if (/\.$/.test(n)) return '이름 끝에 점을 둘 수 없습니다';
  if (Buffer.byteLength(n, 'utf8') > 240) return '이름이 너무 깁니다';
  return '';
}

function same(a, b) {
  const x = path.resolve(a), y = path.resolve(b);
  return process.platform === 'win32' ? x.toLowerCase() === y.toLowerCase() : x === y;
}
/** child 가 parent 자신이거나 그 안에 있는가. */
function inside(child, parent) {
  const rel = path.relative(path.resolve(parent), path.resolve(child));
  return rel === '' || (!!rel && !rel.startsWith('..') && !path.isAbsolute(rel));
}
function isRoot(p) { const r = path.resolve(p); return same(path.parse(r).root, r); }

/** 실제 경로 — \\?\ 접두·8.3 짧은 이름(PROJEC~1)·정션을 풀어 같은 곳은 같은 글자가 되게. 없으면 resolve. */
function canon(p) {
  try { return fs.realpathSync.native(p); } catch (_) { return path.resolve(p); }
}

/** 옮기거나 지우거나 이름을 바꾸면 안 되는 곳. extra = MIVIS 폴더 등.
 *  글자 그대로만 비교하던 동안 \\?\C:\…\Project_Javis · PROJEC~1 · 상위 폴더 C:\vscode_prj 가 통과했다 —
 *  상위 폴더를 휴지통으로 보내면 MIVIS 폴더째 사라진다(감사 실측). 실제 경로로 비교하고 **품은 폴더**도 막는다. */
function protectedReason(p, extra) {
  if (!p) return '경로가 없습니다';
  const c = canon(p);
  if (isRoot(c)) return '드라이브 자체는 다룰 수 없습니다';
  const home = canon(os.homedir());
  if (same(c, home)) return '홈 폴더 자체는 다룰 수 없습니다';
  if (inside(home, c)) return '홈 폴더를 품은 폴더는 다룰 수 없습니다';
  for (const x of (extra || [])) {
    if (!x) continue;
    const cx = canon(x);
    if (same(c, cx)) return 'MIVIS 폴더 자체는 다룰 수 없습니다';
    if (inside(cx, c)) return 'MIVIS 폴더를 품은 폴더는 다룰 수 없습니다';
  }
  return '';
}

function exists(p) { try { fs.lstatSync(p); return true; } catch (_) { return false; } }

/** 같은 이름이 있으면 '이름 (2).확장자' 처럼 비는 이름을 찾는다(탐색기와 같은 방식). */
function uniqueTarget(dir, name) {
  let t = path.join(dir, name);
  if (!exists(t)) return t;
  const ext = path.extname(name), base = ext ? name.slice(0, -ext.length) : name;
  for (let i = 2; i < 1000; i++) {
    t = path.join(dir, base + ' (' + i + ')' + ext);
    if (!exists(t)) return t;
  }
  return null;
}

function fail(e) {
  const code = e && e.code;
  const msg = {
    EACCES: '권한이 없습니다', EPERM: '권한이 없습니다(다른 프로그램이 쓰고 있을 수 있습니다)',
    EBUSY: '다른 프로그램이 쓰고 있습니다', ENOENT: '파일이나 폴더가 없습니다',
    EEXIST: '같은 이름이 이미 있습니다', ENOSPC: '저장 공간이 부족합니다', ENOTEMPTY: '폴더가 비어 있지 않습니다',
  }[code];
  return { ok: false, error: msg || String((e && e.message) || e) };
}

function dirOk(dir) {
  try { return fs.statSync(dir).isDirectory(); } catch (_) { return false; }
}

function rename(p, newName, extra) {
  const why = protectedReason(p, extra);
  if (why) return { ok: false, error: why };
  const bad = checkName(newName);
  if (bad) return { ok: false, error: bad };
  if (!exists(p)) return { ok: false, error: '파일이나 폴더가 없습니다' };
  const target = path.join(path.dirname(p), String(newName).trim());
  if (same(target, p) && path.basename(target) === path.basename(p)) return { ok: true, path: p };
  // 대소문자만 바꾸는 경우(윈도우)는 같은 파일이다 — 그 외에 이미 있으면 덮어쓰지 않는다.
  if (exists(target) && !same(target, p)) return { ok: false, error: '같은 이름이 이미 있습니다' };
  try { fs.renameSync(p, target); return { ok: true, path: target }; } catch (e) { return fail(e); }
}

function mkdir(dir, name) {
  const bad = checkName(name);
  if (bad) return { ok: false, error: bad };
  if (!dirOk(dir)) return { ok: false, error: '폴더가 없습니다' };
  const target = path.join(dir, String(name).trim());
  if (exists(target)) return { ok: false, error: '같은 이름이 이미 있습니다' };
  try { fs.mkdirSync(target); return { ok: true, path: target }; } catch (e) { return fail(e); }
}

function newFile(dir, name) {
  const bad = checkName(name);
  if (bad) return { ok: false, error: bad };
  if (!dirOk(dir)) return { ok: false, error: '폴더가 없습니다' };
  const target = path.join(dir, String(name).trim());
  try { fs.writeFileSync(target, '', { flag: 'wx' }); return { ok: true, path: target }; }   // wx — 있으면 실패(덮어쓰지 않음)
  catch (e) { return fail(e); }
}

// 복사·이동·드라이브 탐색은 비동기다 — Electron 메인 스레드에서 동기로 돌면 수 GB 를 USB 로 옮기는 동안
// 두 창이 모두 '응답 없음'이 되고 모든 IPC(지표·콘솔·기기)가 멈췄다(감사).
const fsp = fs.promises;

async function copy(src, destDir) {
  if (!exists(src)) return { ok: false, error: '복사할 것이 없습니다' };
  if (!dirOk(destDir)) return { ok: false, error: '붙여 넣을 폴더가 없습니다' };
  let st;
  try { st = fs.statSync(src); } catch (e) { return fail(e); }
  if (st.isDirectory() && inside(destDir, src)) return { ok: false, error: '폴더를 그 안으로 복사할 수 없습니다' };
  const target = uniqueTarget(destDir, path.basename(src));
  if (!target) return { ok: false, error: '비는 이름을 찾지 못했습니다' };
  try {
    await fsp.cp(src, target, { recursive: true, errorOnExist: true, force: false, preserveTimestamps: true });
    return { ok: true, path: target };
  } catch (e) { return fail(e); }
}

async function move(src, destDir, extra) {
  const why = protectedReason(src, extra);
  if (why) return { ok: false, error: why };
  if (!exists(src)) return { ok: false, error: '옮길 것이 없습니다' };
  if (!dirOk(destDir)) return { ok: false, error: '붙여 넣을 폴더가 없습니다' };
  if (same(path.dirname(src), destDir)) return { ok: false, error: '이미 이 폴더에 있습니다' };
  let st;
  try { st = fs.statSync(src); } catch (e) { return fail(e); }
  if (st.isDirectory() && inside(destDir, src)) return { ok: false, error: '폴더를 그 안으로 옮길 수 없습니다' };
  const target = uniqueTarget(destDir, path.basename(src));
  if (!target) return { ok: false, error: '비는 이름을 찾지 못했습니다' };
  try { await fsp.rename(src, target); return { ok: true, path: target }; }
  catch (e) {
    if (!e || e.code !== 'EXDEV') return fail(e);
    // 다른 드라이브(USB 등)로 옮기기 — 복사가 **다 끝난 뒤에만** 원본을 지운다. 복사가 실패하면 원본은 그대로.
    try {
      await fsp.cp(src, target, { recursive: true, errorOnExist: true, force: false, preserveTimestamps: true });
    } catch (e2) {
      try { await fsp.rm(target, { recursive: true, force: true }); } catch (_) { /* 반쯤 복사된 것 정리 */ }
      return fail(e2);
    }
    try { await fsp.rm(src, { recursive: true, force: true }); }
    catch (e3) { return { ok: true, path: target, warning: '복사는 됐지만 원래 자리의 것을 지우지 못했습니다' }; }
    return { ok: true, path: target };
  }
}

/** 휴지통으로. trashFn = Electron shell.trashItem (테스트에선 가짜). */
async function trash(p, trashFn, extra) {
  const why = protectedReason(p, extra);
  if (why) return { ok: false, error: why };
  if (!exists(p)) return { ok: false, error: '파일이나 폴더가 없습니다' };
  try { await trashFn(path.resolve(p)); return { ok: true }; }
  catch (e) { return { ok: false, error: '휴지통으로 보내지 못했습니다 — ' + ((e && e.message) || e) }; }
}

/** 왼쪽 '자리' 목록 — 표준 폴더 + 드라이브(USB 포함). getPath = Electron app.getPath. */
async function places(getPath) {
  const out = [];
  const add = (name, kind, key) => {
    let p = '';
    try { p = key === 'home' ? os.homedir() : getPath(key); } catch (_) { return; }
    if (p && dirOk(p)) out.push({ name, kind, path: p });
  };
  add('홈', 'home', 'home');
  add('바탕화면', 'desktop', 'desktop');
  add('문서', 'documents', 'documents');
  add('다운로드', 'downloads', 'downloads');
  add('사진', 'pictures', 'pictures');
  add('동영상', 'videos', 'videos');
  add('음악', 'music', 'music');
  return { ok: true, places: out, drives: await drives() };
}

// 끊긴 네트워크 드라이브는 답이 수십 초 늦다 — 기다리지 않고 '없음'으로 본다.
function within(ms, promise) {
  let t;
  return Promise.race([promise, new Promise((_, rej) => { t = setTimeout(() => rej(new Error('timeout')), ms); })])
    .finally(() => clearTimeout(t));
}

async function drives() {
  const out = [];
  if (process.platform === 'win32') {
    const letters = [];
    for (let c = 65; c <= 90; c++) letters.push(String.fromCharCode(c));
    const seen = await Promise.all(letters.map((l) => within(1500, fsp.readdir(l + ':\\')).then(() => true, () => false)));
    letters.forEach((l, i) => { if (seen[i]) out.push({ name: l + ':', path: l + ':\\' }); });   // 없음·빈 광학·끊긴 드라이브는 뺀다
    return out;
  }
  out.push({ name: '/', path: '/' });
  const user = (() => { try { return os.userInfo().username; } catch (_) { return ''; } })();
  // 리눅스에서 USB 는 보통 여기 붙는다(udisks2 /run/media/사용자, 데비안 계열 /media/사용자).
  for (const base of ['/run/media/' + user, '/media/' + user, '/mnt']) {
    try {
      for (const n of fs.readdirSync(base)) {
        const p = path.join(base, n);
        if (dirOk(p)) out.push({ name: n, path: p });
      }
    } catch (_) { /* 없는 자리 */ }
  }
  return out;
}

module.exports = { checkName, inside, protectedReason, uniqueTarget, rename, mkdir, newFile, copy, move, trash, places, drives };
