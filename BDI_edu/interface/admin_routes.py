"""
관리자(운영자)용 라우트: 시스템 프롬프트 편집기 + 학생 DB 뷰어.

chat_ui 에서 ``app.include_router(router)`` 형태로 마운트한다.
모든 API는 Bearer 토큰 인증을 요구하며, DB/파일 접근은 로그인된 계정 범위로 격리된다.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from config.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter()

ALLOWED_PROMPT_EXT = ".txt"
SELECT_ONLY_RE = re.compile(r"^\s*select\b", re.IGNORECASE)
ALLOWED_TABLES = {
    "conversations",
    "learning_history",
    "bdi_state",
    "unit_progress",
    "quiz_history",
}


# ---------------------------------------------------------------------------
# 인증 헬퍼 (chat_ui.get_email_from_token 재사용)
# ---------------------------------------------------------------------------
def _require_email(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    token = authorization.split(" ", 1)[1]

    # 순환 import 회피: 지연 로드
    from interface.chat_ui import get_email_from_token  # type: ignore

    email = get_email_from_token(token)
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    return email


def _safe_prompt_path(filename: str) -> Path:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="잘못된 파일명입니다.")
    if not filename.endswith(ALLOWED_PROMPT_EXT):
        raise HTTPException(status_code=400, detail="허용되지 않은 확장자입니다.")
    path = (settings.system_prompt_dir / filename).resolve()
    # 부모 탈출 방지
    if settings.system_prompt_dir.resolve() not in path.parents and path.parent != settings.system_prompt_dir.resolve():
        raise HTTPException(status_code=400, detail="경로 탈출이 감지되었습니다.")
    return path


def _student_db_path(email: str) -> Path:
    safe_email = email.replace("@", "_").replace(".", "_")
    return settings.students_db_dir / f"{safe_email}.db"


def _student_conn(email: str, read_only: bool = False) -> sqlite3.Connection:
    path = _student_db_path(email)
    if not path.exists():
        raise HTTPException(status_code=404, detail="학생 DB가 아직 없습니다. 채팅을 먼저 시작해 주세요.")
    if read_only:
        uri = f"file:{path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


# ===========================================================================
# 프롬프트 관리 API
# ===========================================================================
class PromptSaveRequest(BaseModel):
    content: str


@router.get("/api/prompts")
def list_prompts(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    _require_email(authorization)
    files = []
    for p in sorted(settings.system_prompt_dir.glob(f"*{ALLOWED_PROMPT_EXT}")):
        files.append(
            {
                "filename": p.name,
                "size": p.stat().st_size,
                "modified": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return {"readonly": settings.readonly_protect, "files": files}


@router.get("/api/prompts/{filename}")
def read_prompt(filename: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    _require_email(authorization)
    path = _safe_prompt_path(filename)
    if not path.exists():
        raise HTTPException(status_code=404, detail="파일이 없습니다.")
    return {
        "filename": filename,
        "content": path.read_text(encoding="utf-8"),
        "readonly": settings.readonly_protect,
    }


@router.put("/api/prompts/{filename}")
def save_prompt(
    filename: str,
    body: PromptSaveRequest,
    authorization: Optional[str] = Header(None),
) -> Dict[str, Any]:
    email = _require_email(authorization)
    if settings.readonly_protect:
        raise HTTPException(status_code=403, detail="읽기 전용 모드입니다. .env의 BDI_READONLY_PROTECT=false 로 설정하세요.")
    path = _safe_prompt_path(filename)

    # 버전 백업
    if path.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = settings.prompt_history_dir / f"{filename}.{ts}.txt"
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        logger.info(f"[{email}] prompt backup: {backup.name}")

    path.write_text(body.content, encoding="utf-8")
    logger.info(f"[{email}] prompt saved: {filename} ({len(body.content)} chars)")
    return {"success": True, "filename": filename}


@router.get("/api/prompts/{filename}/history")
def list_prompt_history(filename: str, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    _require_email(authorization)
    _safe_prompt_path(filename)  # validate name only
    history = []
    for p in sorted(settings.prompt_history_dir.glob(f"{filename}.*.txt"), reverse=True):
        history.append(
            {
                "version": p.name,
                "size": p.stat().st_size,
                "modified": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return {"filename": filename, "history": history}


@router.get("/api/prompts/{filename}/history/{version}")
def read_prompt_version(
    filename: str, version: str, authorization: Optional[str] = Header(None)
) -> Dict[str, Any]:
    _require_email(authorization)
    _safe_prompt_path(filename)
    if "/" in version or "\\" in version or ".." in version or not version.startswith(filename):
        raise HTTPException(status_code=400, detail="잘못된 버전명입니다.")
    path = settings.prompt_history_dir / version
    if not path.exists():
        raise HTTPException(status_code=404, detail="해당 버전이 없습니다.")
    return {"version": version, "content": path.read_text(encoding="utf-8")}


@router.post("/api/prompts/{filename}/restore")
def restore_prompt(
    filename: str, version: str, authorization: Optional[str] = Header(None)
) -> Dict[str, Any]:
    email = _require_email(authorization)
    if settings.readonly_protect:
        raise HTTPException(status_code=403, detail="읽기 전용 모드입니다.")
    path = _safe_prompt_path(filename)
    if "/" in version or "\\" in version or ".." in version or not version.startswith(filename):
        raise HTTPException(status_code=400, detail="잘못된 버전명입니다.")
    src = settings.prompt_history_dir / version
    if not src.exists():
        raise HTTPException(status_code=404, detail="해당 버전이 없습니다.")

    # 현재 본을 백업 후 복원
    if path.exists():
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        (settings.prompt_history_dir / f"{filename}.{ts}.txt").write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8"
        )
    path.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    logger.info(f"[{email}] prompt restored: {filename} <- {version}")
    return {"success": True, "filename": filename, "restored_from": version}


# ===========================================================================
# DB 뷰어 API (로그인 계정 DB 한정)
# ===========================================================================
class SqlQueryRequest(BaseModel):
    sql: str


@router.get("/api/db/tables")
def list_tables(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    try:
        conn = _student_conn(email, read_only=True)
    except HTTPException:
        return {"email": email, "tables": [], "exists": False}
    try:
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        tables = [r["name"] for r in cur.fetchall()]
    finally:
        conn.close()
    return {"email": email, "tables": tables, "exists": True}


@router.get("/api/db/table/{table}")
def read_table(
    table: str,
    limit: int = 100,
    offset: int = 0,
    authorization: Optional[str] = Header(None),
) -> Dict[str, Any]:
    email = _require_email(authorization)
    if table not in ALLOWED_TABLES:
        raise HTTPException(status_code=400, detail=f"허용되지 않은 테이블입니다: {table}")
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    conn = _student_conn(email, read_only=True)
    try:
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY 1 DESC LIMIT ? OFFSET ?", (limit, offset))
        rows = [dict(r) for r in cur.fetchall()]
        cols = [c[0] for c in cur.description] if cur.description else []
        total = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
    finally:
        conn.close()
    return {"table": table, "columns": cols, "rows": rows, "total": total, "limit": limit, "offset": offset}


@router.post("/api/db/query")
def run_query(body: SqlQueryRequest, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    sql = (body.sql or "").strip().rstrip(";")
    if not sql:
        raise HTTPException(status_code=400, detail="SQL이 비어 있습니다.")
    if ";" in sql:
        raise HTTPException(status_code=400, detail="다중 문(semicolon)은 허용되지 않습니다.")
    if not SELECT_ONLY_RE.match(sql):
        raise HTTPException(status_code=400, detail="SELECT 쿼리만 허용됩니다.")
    if " limit " not in sql.lower():
        sql = f"{sql} LIMIT 1000"

    conn = _student_conn(email, read_only=True)
    try:
        # 강제 read-only 보강
        try:
            conn.execute("PRAGMA query_only = ON")
        except Exception:
            pass
        try:
            cur = conn.execute(sql)
            rows = [dict(r) for r in cur.fetchall()]
            cols = [c[0] for c in cur.description] if cur.description else []
        except sqlite3.Error as e:
            raise HTTPException(status_code=400, detail=f"SQL 오류: {e}")
    finally:
        conn.close()
    logger.info(f"[{email}] sql query ok: {sql[:120]}")
    return {"columns": cols, "rows": rows, "count": len(rows), "sql": sql}


# ===========================================================================
# HTML 페이지 렌더링
# ===========================================================================
def _render_page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>{title} · BDI Tutor</title>
<style>
* {{ box-sizing: border-box; }}
body {{ margin:0; font-family:'Segoe UI',-apple-system,sans-serif; background:#f5f7fb; color:#1f2937; }}
.topbar {{ display:flex; align-items:center; gap:1.5rem; padding:0.85rem 1.5rem; background:linear-gradient(135deg,#667eea 0%,#764ba2 100%); color:#fff; box-shadow:0 2px 6px rgba(0,0,0,0.15); }}
.topbar .brand {{ font-weight:700; font-size:1.05rem; }}
.topbar nav {{ display:flex; gap:0.5rem; flex:1; }}
.topbar nav a {{ color:#fff; text-decoration:none; padding:0.35rem 0.85rem; border-radius:6px; font-size:0.9rem; opacity:0.85; transition:all 0.15s; }}
.topbar nav a:hover {{ background:rgba(255,255,255,0.15); opacity:1; }}
.topbar nav a.active {{ background:rgba(255,255,255,0.25); opacity:1; font-weight:600; }}
.topbar .user {{ font-size:0.85rem; opacity:0.9; }}
.topbar .user button {{ margin-left:0.75rem; background:rgba(255,255,255,0.18); border:none; color:#fff; padding:0.35rem 0.75rem; border-radius:5px; cursor:pointer; }}
.topbar .user button:hover {{ background:rgba(255,255,255,0.3); }}
.container {{ max-width:1400px; margin:1.5rem auto; padding:0 1.25rem; }}
.card {{ background:#fff; border-radius:10px; padding:1.25rem; box-shadow:0 1px 3px rgba(0,0,0,0.08); }}
.readonly-banner {{ background:#fef3c7; color:#92400e; padding:0.6rem 1rem; border-radius:8px; margin-bottom:1rem; font-size:0.9rem; }}
h2 {{ margin-top:0; }}
button.primary {{ background:#667eea; color:#fff; border:none; padding:0.55rem 1.1rem; border-radius:6px; cursor:pointer; font-weight:600; }}
button.primary:hover {{ background:#5568d3; }}
button.primary:disabled {{ background:#cbd5e1; cursor:not-allowed; }}
button.ghost {{ background:transparent; border:1px solid #cbd5e1; padding:0.45rem 0.9rem; border-radius:6px; cursor:pointer; color:#475569; }}
table {{ width:100%; border-collapse:collapse; font-size:0.85rem; }}
th, td {{ padding:0.5rem 0.65rem; border-bottom:1px solid #e5e7eb; text-align:left; vertical-align:top; }}
th {{ background:#f1f5f9; font-weight:600; position:sticky; top:0; }}
tbody tr:hover {{ background:#f8fafc; }}
td {{ max-width:320px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
td:hover {{ white-space:normal; word-break:break-word; }}
textarea {{ width:100%; font-family:'Consolas','Monaco',monospace; font-size:0.88rem; padding:0.75rem; border:1px solid #cbd5e1; border-radius:6px; resize:vertical; }}
input[type=text] {{ width:100%; padding:0.55rem 0.75rem; border:1px solid #cbd5e1; border-radius:6px; font-family:'Consolas',monospace; font-size:0.88rem; }}
.flex {{ display:flex; gap:1rem; }}
.sidebar {{ width:260px; flex-shrink:0; }}
.sidebar ul {{ list-style:none; padding:0; margin:0; }}
.sidebar li {{ padding:0.55rem 0.75rem; border-radius:6px; cursor:pointer; margin-bottom:0.25rem; font-size:0.9rem; }}
.sidebar li:hover {{ background:#eef2ff; }}
.sidebar li.active {{ background:#667eea; color:#fff; font-weight:600; }}
.main {{ flex:1; min-width:0; }}
.tabs {{ display:flex; gap:0.25rem; border-bottom:1px solid #e5e7eb; margin-bottom:1rem; }}
.tabs button {{ background:transparent; border:none; padding:0.6rem 1rem; cursor:pointer; font-size:0.9rem; color:#64748b; border-bottom:2px solid transparent; }}
.tabs button.active {{ color:#667eea; border-bottom-color:#667eea; font-weight:600; }}
.meta {{ font-size:0.8rem; color:#64748b; margin:0.25rem 0 0.75rem; }}
.toast {{ position:fixed; bottom:1.5rem; right:1.5rem; background:#1f2937; color:#fff; padding:0.75rem 1.25rem; border-radius:8px; box-shadow:0 4px 12px rgba(0,0,0,0.2); opacity:0; transition:opacity 0.2s; }}
.toast.show {{ opacity:1; }}
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">🎓 BDI Tutor</div>
  <nav id="navBar">
    <a href="/chat">튜터 채팅</a>
    <a href="/admin/prompts">프롬프트 관리</a>
    <a href="/admin/db">DB 상태</a>
  </nav>
  <div class="user" id="userBar"></div>
</div>
<div class="container">{body}</div>
<div class="toast" id="toast"></div>
<script>
const token = localStorage.getItem('bdi_access_token') || '';
const email = localStorage.getItem('bdi_user_email') || '';
if (!token) {{
  alert('로그인이 필요합니다. /chat 으로 이동합니다.');
  location.href = '/chat';
}}
document.getElementById('userBar').innerHTML =
  (email ? `<span>${{email}}</span>` : '') +
  `<button onclick="logout()">로그아웃</button>`;
function logout() {{
  localStorage.removeItem('bdi_access_token');
  localStorage.removeItem('bdi_user_email');
  location.href = '/chat';
}}
// 현재 페이지 강조
document.querySelectorAll('#navBar a').forEach(a => {{
  if (location.pathname.startsWith(a.getAttribute('href')) && a.getAttribute('href') !== '/chat') {{
    a.classList.add('active');
  }} else if (a.getAttribute('href') === '/chat' && location.pathname === '/chat') {{
    a.classList.add('active');
  }}
}});
function authHeaders() {{ return {{ 'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json' }}; }}
function toast(msg) {{
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), 2200);
}}
async function api(url, opts={{}}) {{
  const r = await fetch(url, {{ headers: authHeaders(), ...opts }});
  if (!r.ok) {{
    const err = await r.json().catch(() => ({{detail: r.statusText}}));
    throw new Error(err.detail || r.statusText);
  }}
  return r.json();
}}
</script>
</body>
</html>"""


_PROMPTS_BODY = r"""
<div id="roBanner" class="readonly-banner" style="display:none">
  🔒 읽기 전용 모드입니다. .env의 <code>BDI_READONLY_PROTECT=false</code>로 설정하면 편집할 수 있습니다.
</div>
<div class="card">
  <h2>시스템 프롬프트 관리</h2>
  <div class="flex">
    <div class="sidebar">
      <ul id="fileList"></ul>
    </div>
    <div class="main">
      <div class="tabs">
        <button class="active" data-tab="editor" onclick="switchTab('editor')">편집기</button>
        <button data-tab="history" onclick="switchTab('history')">버전 이력</button>
      </div>
      <div id="tab-editor">
        <div class="meta" id="currentMeta">파일을 선택하세요.</div>
        <textarea id="editor" rows="24" placeholder="좌측에서 프롬프트 파일을 선택하세요."></textarea>
        <div style="margin-top:0.75rem; display:flex; gap:0.5rem; justify-content:flex-end;">
          <button class="ghost" onclick="reload()">다시 불러오기</button>
          <button class="primary" id="saveBtn" onclick="save()">저장</button>
        </div>
      </div>
      <div id="tab-history" style="display:none">
        <div class="meta">저장 직전 스냅샷이 자동 백업됩니다.</div>
        <table>
          <thead><tr><th>버전</th><th>크기</th><th>시각</th><th></th></tr></thead>
          <tbody id="historyBody"></tbody>
        </table>
      </div>
    </div>
  </div>
</div>
<script>
let current = null;
let readonly = false;
async function loadList() {
  const data = await api('/api/prompts');
  readonly = data.readonly;
  if (readonly) {
    document.getElementById('roBanner').style.display = 'block';
    document.getElementById('saveBtn').disabled = true;
    document.getElementById('saveBtn').title = '읽기 전용 모드';
  }
  const ul = document.getElementById('fileList');
  ul.innerHTML = '';
  data.files.forEach(f => {
    const li = document.createElement('li');
    li.textContent = f.filename;
    li.onclick = () => select(f.filename);
    ul.appendChild(li);
  });
  const urlFile = new URLSearchParams(location.search).get('file');
  const preferred = urlFile && data.files.some(f => f.filename === urlFile) ? urlFile : null;
  if (preferred) select(preferred);
  else if (data.files.length) select(data.files[0].filename);
}
async function select(filename) {
  current = filename;
  document.querySelectorAll('#fileList li').forEach(li => {
    li.classList.toggle('active', li.textContent === filename);
  });
  const d = await api('/api/prompts/' + encodeURIComponent(filename));
  document.getElementById('editor').value = d.content;
  document.getElementById('currentMeta').textContent = filename + ' · ' + d.content.length + ' 자';
  if (document.getElementById('tab-history').style.display !== 'none') loadHistory();
}
async function reload() { if (current) select(current); }
async function save() {
  if (!current) return;
  const content = document.getElementById('editor').value;
  try {
    await api('/api/prompts/' + encodeURIComponent(current), {
      method: 'PUT', body: JSON.stringify({content})
    });
    toast('저장 완료: ' + current);
  } catch (e) { toast('저장 실패: ' + e.message); }
}
async function loadHistory() {
  if (!current) return;
  const d = await api('/api/prompts/' + encodeURIComponent(current) + '/history');
  const tb = document.getElementById('historyBody');
  tb.innerHTML = '';
  d.history.forEach(h => {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${h.version}</td><td>${h.size}</td><td>${h.modified}</td>
      <td><button class="ghost" onclick="preview('${h.version}')">보기</button>
      <button class="ghost" ${readonly?'disabled':''} onclick="restore('${h.version}')">복원</button></td>`;
    tb.appendChild(tr);
  });
  if (!d.history.length) tb.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#94a3b8">백업 이력이 없습니다.</td></tr>';
}
async function preview(version) {
  const d = await api('/api/prompts/' + encodeURIComponent(current) + '/history/' + encodeURIComponent(version));
  document.getElementById('editor').value = d.content;
  document.getElementById('currentMeta').textContent = '[미리보기] ' + version;
  switchTab('editor');
}
async function restore(version) {
  if (!confirm('이 버전으로 되돌립니다. 현재 본은 자동 백업됩니다. 계속할까요?')) return;
  try {
    await api('/api/prompts/' + encodeURIComponent(current) + '/restore?version=' + encodeURIComponent(version), { method: 'POST' });
    toast('복원 완료'); select(current);
  } catch (e) { toast('복원 실패: ' + e.message); }
}
function switchTab(name) {
  document.querySelectorAll('.tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.getElementById('tab-editor').style.display = name === 'editor' ? 'block' : 'none';
  document.getElementById('tab-history').style.display = name === 'history' ? 'block' : 'none';
  if (name === 'history') loadHistory();
}
loadList().catch(e => toast('목록 로드 실패: ' + e.message));
</script>
"""


_DB_BODY = r"""
<div class="card">
  <h2>계정 DB 상태</h2>
  <div class="meta" id="dbMeta">로그인된 계정의 개인 DB를 조회합니다.</div>
  <div class="tabs" id="tabBar"></div>
  <div id="tableArea">
    <div class="meta" id="tableMeta"></div>
    <div style="overflow:auto; max-height:520px; border:1px solid #e5e7eb; border-radius:6px;">
      <table id="dataTable"><thead></thead><tbody></tbody></table>
    </div>
  </div>
  <h3 style="margin-top:2rem">SQL 실행 (SELECT 전용)</h3>
  <div class="meta">개인 DB에 대해서만 실행됩니다. 세미콜론/다중 문은 차단되며 LIMIT이 없으면 자동으로 1000이 부착됩니다.</div>
  <input type="text" id="sqlInput" value="SELECT * FROM conversations ORDER BY id DESC LIMIT 20"/>
  <div style="margin-top:0.5rem; text-align:right;">
    <button class="primary" onclick="runSql()">실행</button>
  </div>
  <div id="sqlResult" style="margin-top:1rem;"></div>
</div>
<script>
let currentTable = null;
async function init() {
  const d = await api('/api/db/tables');
  document.getElementById('dbMeta').textContent = d.email + (d.exists ? '' : ' · DB 없음 (채팅을 시작해 주세요)');
  const bar = document.getElementById('tabBar');
  bar.innerHTML = '';
  d.tables.forEach((t, i) => {
    const b = document.createElement('button');
    b.textContent = t; b.dataset.tab = t;
    b.onclick = () => loadTable(t);
    if (i === 0) b.classList.add('active');
    bar.appendChild(b);
  });
  if (d.tables.length) loadTable(d.tables[0]);
}
async function loadTable(name) {
  currentTable = name;
  document.querySelectorAll('#tabBar button').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  try {
    const d = await api('/api/db/table/' + encodeURIComponent(name) + '?limit=100');
    renderRows(d.columns, d.rows);
    document.getElementById('tableMeta').textContent = `${name} · 총 ${d.total} 행 (최근 ${d.rows.length}개 표시)`;
  } catch (e) { toast('테이블 로드 실패: ' + e.message); }
}
function renderRows(cols, rows) {
  const tbl = document.getElementById('dataTable');
  tbl.querySelector('thead').innerHTML = '<tr>' + cols.map(c => `<th>${c}</th>`).join('') + '</tr>';
  tbl.querySelector('tbody').innerHTML = rows.length
    ? rows.map(r => '<tr>' + cols.map(c => `<td>${(r[c]===null?'':String(r[c])).replace(/</g,'&lt;')}</td>`).join('') + '</tr>').join('')
    : `<tr><td colspan="${cols.length||1}" style="text-align:center;color:#94a3b8">행이 없습니다.</td></tr>`;
}
async function runSql() {
  const sql = document.getElementById('sqlInput').value;
  try {
    const d = await api('/api/db/query', { method: 'POST', body: JSON.stringify({sql}) });
    const el = document.getElementById('sqlResult');
    const cols = d.columns;
    el.innerHTML = `<div class="meta">${d.count} 행 · ${d.sql}</div>
      <div style="overflow:auto; max-height:480px; border:1px solid #e5e7eb; border-radius:6px;">
        <table><thead><tr>${cols.map(c=>`<th>${c}</th>`).join('')}</tr></thead>
        <tbody>${d.rows.map(r=>'<tr>'+cols.map(c=>`<td>${(r[c]===null?'':String(r[c])).replace(/</g,'&lt;')}</td>`).join('')+'</tr>').join('')}</tbody></table></div>`;
  } catch (e) {
    document.getElementById('sqlResult').innerHTML = `<div class="readonly-banner">${e.message}</div>`;
  }
}
init().catch(e => toast('초기화 실패: ' + e.message));
</script>
"""


@router.get("/admin/prompts", response_class=HTMLResponse)
def prompts_page() -> str:
    return _render_page("프롬프트 관리", _PROMPTS_BODY)


@router.get("/admin/db", response_class=HTMLResponse)
def db_page() -> str:
    return _render_page("DB 상태", _DB_BODY)
