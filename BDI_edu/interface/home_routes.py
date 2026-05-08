"""
로그인 후 메인 랜딩 페이지(/home)와 학습 기록 페이지(/history-view).
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse

from config.settings import settings

logger = logging.getLogger(__name__)
router = APIRouter()


def _require_email(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    token = authorization.split(" ", 1)[1]
    from interface.chat_ui import get_email_from_token  # type: ignore

    email = get_email_from_token(token)
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    return email


def _student_db(email: str) -> Path:
    safe = email.replace("@", "_").replace(".", "_")
    return settings.students_db_dir / f"{safe}.db"


@router.get("/api/home/summary")
def home_summary(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    db = _student_db(email)
    stats = {"conversations": 0, "quizzes": 0, "units_studied": 0, "last_topic": None}
    if db.exists():
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            try:
                stats["conversations"] = conn.execute(
                    "SELECT COUNT(*) AS c FROM conversations"
                ).fetchone()["c"]
            except sqlite3.Error:
                pass
            try:
                stats["quizzes"] = conn.execute(
                    "SELECT COUNT(*) AS c FROM quiz_history"
                ).fetchone()["c"]
            except sqlite3.Error:
                pass
            try:
                stats["units_studied"] = conn.execute(
                    "SELECT COUNT(*) AS c FROM unit_progress"
                ).fetchone()["c"]
            except sqlite3.Error:
                pass
            try:
                row = conn.execute(
                    "SELECT topic FROM conversations WHERE topic IS NOT NULL "
                    "ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if row:
                    stats["last_topic"] = row["topic"]
            except sqlite3.Error:
                pass
        finally:
            conn.close()
    return {"email": email, "stats": stats}


@router.get("/api/history/recent")
def recent_history(limit: int = 30, authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    email = _require_email(authorization)
    limit = max(1, min(limit, 200))
    db = _student_db(email)
    conversations, quizzes, units = [], [], []
    if db.exists():
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            try:
                conversations = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, question, answer, intention, topic, timestamp "
                        "FROM conversations ORDER BY id DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                ]
            except sqlite3.Error:
                pass
            try:
                quizzes = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, unit_name, question, user_answer, is_correct, score, timestamp "
                        "FROM quiz_history ORDER BY id DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                ]
            except sqlite3.Error:
                pass
            try:
                units = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT unit_name, study_count, quiz_count, correct_count, "
                        "mastery_level, last_updated FROM unit_progress "
                        "ORDER BY last_updated DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                ]
            except sqlite3.Error:
                pass
        finally:
            conn.close()
    return {"conversations": conversations, "quizzes": quizzes, "units": units}


# ---------------------------------------------------------------------------
# 공통 레이아웃 (헤더 + 네비게이션)
# ---------------------------------------------------------------------------
def _layout(title: str, body: str, extra_head: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>{title} · BDI Tutor</title>
{extra_head}
<style>
* {{ box-sizing: border-box; }}
body {{ margin:0; font-family:'Segoe UI','Malgun Gothic',sans-serif;
       background:linear-gradient(135deg,#f5f7fb 0%,#eef2ff 100%); color:#1f2937; min-height:100vh; }}
.topbar {{ display:flex; align-items:center; gap:1.25rem; padding:0.85rem 1.5rem;
          background:linear-gradient(135deg,#667eea 0%,#764ba2 100%);
          color:#fff; box-shadow:0 2px 10px rgba(0,0,0,0.12); }}
.topbar .brand {{ font-weight:700; font-size:1.1rem; }}
.topbar nav {{ display:flex; gap:0.4rem; flex:1; }}
.topbar nav a {{ color:#fff; text-decoration:none; padding:0.45rem 0.95rem;
                border-radius:20px; font-size:0.88rem; font-weight:500;
                background:rgba(255,255,255,0.1); border:1px solid rgba(255,255,255,0.25);
                transition:all 0.15s; }}
.topbar nav a:hover {{ background:rgba(255,255,255,0.25); }}
.topbar nav a.active {{ background:rgba(255,255,255,0.3); font-weight:600; }}
.topbar .user {{ font-size:0.85rem; opacity:0.9; display:flex; align-items:center; gap:0.75rem; }}
.topbar .user button {{ background:rgba(255,255,255,0.18); border:1px solid rgba(255,255,255,0.4);
                       color:#fff; padding:0.35rem 0.85rem; border-radius:18px; cursor:pointer; font-size:0.8rem; }}
.topbar .user button:hover {{ background:rgba(255,255,255,0.3); }}
.container {{ max-width:1280px; margin:2rem auto; padding:0 1.5rem; }}
.card {{ background:#fff; border-radius:14px; padding:1.5rem; box-shadow:0 2px 8px rgba(0,0,0,0.06); }}
h1 {{ margin-top:0; }}
.toast {{ position:fixed; bottom:1.5rem; right:1.5rem; background:#1f2937; color:#fff;
         padding:0.8rem 1.3rem; border-radius:10px; box-shadow:0 4px 15px rgba(0,0,0,0.25);
         opacity:0; transition:opacity 0.2s; z-index:9999; }}
.toast.show {{ opacity:1; }}
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">🎓 BDI Tutor</div>
  <nav id="navBar">
    <a href="/home">홈</a>
    <a href="/chat">튜터 채팅</a>
    <a href="/pdf-study">PDF 학습</a>
    <a href="/history-view">학습 기록</a>
    <a href="/admin/prompts">프롬프트 관리</a>
    <a href="/admin/db">DB 상태</a>
  </nav>
  <div class="user" id="userBar"></div>
</div>
<div class="container">{body}</div>
<div class="toast" id="toast"></div>
<script>
const TOKEN = localStorage.getItem('bdi_access_token') || '';
const EMAIL = localStorage.getItem('bdi_user_email') || '';
if (!TOKEN) {{ location.href = '/chat'; }}
document.getElementById('userBar').innerHTML =
  (EMAIL ? '<span>' + EMAIL + '</span>' : '') +
  '<button onclick="logout()">로그아웃</button>';
function logout() {{
  fetch('/auth/logout', {{ method:'POST', headers:{{'Authorization':'Bearer '+TOKEN}} }}).catch(()=>{{}});
  localStorage.removeItem('bdi_access_token');
  localStorage.removeItem('bdi_user_email');
  location.href = '/chat';
}}
document.querySelectorAll('#navBar a').forEach(a => {{
  if (a.getAttribute('href') === location.pathname) a.classList.add('active');
}});
function authHeaders(extra) {{
  return Object.assign({{'Authorization':'Bearer '+TOKEN,'Content-Type':'application/json'}}, extra||{{}});
}}
async function api(url, opts) {{
  opts = opts || {{}};
  const headers = opts.headers || authHeaders();
  const r = await fetch(url, Object.assign({{}}, opts, {{headers}}));
  if (!r.ok) {{
    const err = await r.json().catch(()=>({{detail:r.statusText}}));
    throw new Error(err.detail || r.statusText);
  }}
  return r.json();
}}
function toast(msg) {{
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  setTimeout(()=>t.classList.remove('show'), 2500);
}}
function escapeHtml(s) {{
  return (s==null?'':String(s)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}
</script>
</body>
</html>"""


_HOME_BODY = r"""
<div style="text-align:center; margin-bottom:2rem;">
  <h1 style="font-size:2rem; margin-bottom:0.5rem;">🎓 BDI 학습 허브</h1>
  <p style="color:#64748b;">학습할 방법을 선택하세요.</p>
</div>

<div class="stats-row" id="statsRow" style="display:flex; gap:1rem; margin-bottom:2rem; justify-content:center; flex-wrap:wrap;">
  <div class="stat"><div class="num" id="stConv">-</div><div class="lbl">누적 대화</div></div>
  <div class="stat"><div class="num" id="stQuiz">-</div><div class="lbl">퀴즈 기록</div></div>
  <div class="stat"><div class="num" id="stUnit">-</div><div class="lbl">학습 단원</div></div>
</div>

<div class="card-grid">
  <a class="feature-card" href="/chat">
    <div class="icon">💬</div>
    <h2>튜터 채팅 바로가기</h2>
    <p>BDI 파이프라인으로 한국사 질문에 답하고, 수준에 맞춘 설명·예제·퀴즈를 제공합니다.</p>
    <span class="go">시작하기 →</span>
  </a>
  <a class="feature-card" href="/pdf-study">
    <div class="icon">📄</div>
    <h2>PDF 업로드 학습</h2>
    <p>논문·발표자료·교재 PDF를 업로드하면 해당 문서 내용을 중심으로 질문·답변과 퀴즈를 생성합니다.</p>
    <span class="go">업로드하기 →</span>
  </a>
  <a class="feature-card" href="/history-view">
    <div class="icon">📊</div>
    <h2>최근 학습 기록 확인</h2>
    <p>대화 이력, 단원별 숙련도, 퀴즈 결과를 한 번에 확인하고 복습 지점을 파악합니다.</p>
    <span class="go">확인하기 →</span>
  </a>
</div>

<style>
.stat { background:#fff; border-radius:12px; padding:1rem 1.5rem; min-width:140px;
        box-shadow:0 1px 4px rgba(0,0,0,0.05); text-align:center; }
.stat .num { font-size:1.8rem; font-weight:700; color:#667eea; }
.stat .lbl { font-size:0.82rem; color:#64748b; margin-top:0.2rem; }
.card-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:1.25rem; }
.feature-card { display:block; background:#fff; border-radius:14px; padding:1.75rem 1.5rem;
                text-decoration:none; color:inherit; box-shadow:0 2px 8px rgba(0,0,0,0.06);
                border:1px solid #e5e7eb; transition:all 0.2s; position:relative; overflow:hidden; }
.feature-card::before { content:''; position:absolute; top:0; left:0; right:0; height:4px;
                        background:linear-gradient(90deg,#667eea,#764ba2); }
.feature-card:hover { transform:translateY(-4px); box-shadow:0 8px 24px rgba(102,126,234,0.18);
                      border-color:#667eea; }
.feature-card .icon { font-size:2.4rem; margin-bottom:0.75rem; }
.feature-card h2 { margin:0 0 0.5rem; font-size:1.15rem; }
.feature-card p { margin:0 0 1rem; color:#64748b; font-size:0.9rem; line-height:1.5; }
.feature-card .go { color:#667eea; font-weight:600; font-size:0.88rem; }
</style>
<script>
api('/api/home/summary').then(d => {
  document.getElementById('stConv').textContent = d.stats.conversations || 0;
  document.getElementById('stQuiz').textContent = d.stats.quizzes || 0;
  document.getElementById('stUnit').textContent = d.stats.units_studied || 0;
}).catch(e => toast('요약 로드 실패: ' + e.message));
</script>
"""


_HISTORY_BODY = r"""
<div class="card">
  <h1>최근 학습 기록</h1>
  <p style="color:#64748b;">내 계정의 대화·퀴즈·단원 진행도를 한눈에 확인합니다.</p>
  <div class="tabs" style="display:flex; gap:0.25rem; border-bottom:1px solid #e5e7eb; margin:1rem 0;">
    <button class="tab-btn active" data-tab="conv" onclick="switchTab('conv')">대화 이력</button>
    <button class="tab-btn" data-tab="quiz" onclick="switchTab('quiz')">퀴즈 기록</button>
    <button class="tab-btn" data-tab="unit" onclick="switchTab('unit')">단원별 진행도</button>
  </div>
  <div id="tab-conv"></div>
  <div id="tab-quiz" style="display:none"></div>
  <div id="tab-unit" style="display:none"></div>
</div>
<style>
.tab-btn { background:transparent; border:none; padding:0.6rem 1.1rem; cursor:pointer;
           font-size:0.92rem; color:#64748b; border-bottom:2px solid transparent; }
.tab-btn.active { color:#667eea; border-bottom-color:#667eea; font-weight:600; }
table { width:100%; border-collapse:collapse; font-size:0.88rem; }
th, td { padding:0.55rem 0.7rem; border-bottom:1px solid #e5e7eb; text-align:left; vertical-align:top; }
th { background:#f1f5f9; font-weight:600; }
td { max-width:360px; overflow:hidden; text-overflow:ellipsis; }
tr:hover { background:#f8fafc; }
.badge { display:inline-block; padding:0.15rem 0.55rem; border-radius:10px; font-size:0.75rem; font-weight:600; }
.badge-ok { background:#d1fae5; color:#065f46; }
.badge-no { background:#fee2e2; color:#991b1b; }
.empty { text-align:center; color:#94a3b8; padding:2rem; }
</style>
<script>
function switchTab(name) {
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  ['conv','quiz','unit'].forEach(t => document.getElementById('tab-'+t).style.display = (t===name?'block':'none'));
}
function renderConv(rows) {
  if (!rows.length) return '<div class="empty">대화 이력이 없습니다.</div>';
  return '<table><thead><tr><th>#</th><th>질문</th><th>답변</th><th>의도</th><th>주제</th><th>시간</th></tr></thead><tbody>' +
    rows.map(r => '<tr>' +
      '<td>'+r.id+'</td>' +
      '<td title="'+escapeHtml(r.question)+'">'+escapeHtml((r.question||'').slice(0,80))+'</td>' +
      '<td title="'+escapeHtml(r.answer)+'">'+escapeHtml((r.answer||'').slice(0,100))+'</td>' +
      '<td>'+escapeHtml(r.intention||'')+'</td>' +
      '<td>'+escapeHtml(r.topic||'')+'</td>' +
      '<td>'+escapeHtml(r.timestamp||'')+'</td>' +
    '</tr>').join('') + '</tbody></table>';
}
function renderQuiz(rows) {
  if (!rows.length) return '<div class="empty">퀴즈 기록이 없습니다.</div>';
  return '<table><thead><tr><th>#</th><th>단원</th><th>문제</th><th>내 답</th><th>결과</th><th>점수</th><th>시간</th></tr></thead><tbody>' +
    rows.map(r => '<tr>' +
      '<td>'+r.id+'</td>' +
      '<td>'+escapeHtml(r.unit_name||'')+'</td>' +
      '<td title="'+escapeHtml(r.question)+'">'+escapeHtml((r.question||'').slice(0,90))+'</td>' +
      '<td>'+escapeHtml(r.user_answer||'')+'</td>' +
      '<td>' + (r.is_correct ? '<span class="badge badge-ok">정답</span>' : '<span class="badge badge-no">오답</span>') + '</td>' +
      '<td>'+(r.score==null?'':r.score)+'</td>' +
      '<td>'+escapeHtml(r.timestamp||'')+'</td>' +
    '</tr>').join('') + '</tbody></table>';
}
function renderUnit(rows) {
  if (!rows.length) return '<div class="empty">단원 진행 기록이 없습니다.</div>';
  return '<table><thead><tr><th>단원</th><th>학습</th><th>퀴즈</th><th>정답</th><th>숙련도</th><th>최근</th></tr></thead><tbody>' +
    rows.map(r => '<tr>' +
      '<td>'+escapeHtml(r.unit_name||'')+'</td>' +
      '<td>'+(r.study_count||0)+'</td>' +
      '<td>'+(r.quiz_count||0)+'</td>' +
      '<td>'+(r.correct_count||0)+'</td>' +
      '<td>'+escapeHtml(r.mastery_level||'unknown')+'</td>' +
      '<td>'+escapeHtml(r.last_updated||'')+'</td>' +
    '</tr>').join('') + '</tbody></table>';
}
api('/api/history/recent?limit=100').then(d => {
  document.getElementById('tab-conv').innerHTML = renderConv(d.conversations || []);
  document.getElementById('tab-quiz').innerHTML = renderQuiz(d.quizzes || []);
  document.getElementById('tab-unit').innerHTML = renderUnit(d.units || []);
}).catch(e => toast('로드 실패: '+ e.message));
</script>
"""


@router.get("/home", response_class=HTMLResponse)
def home_page() -> str:
    return _layout("홈", _HOME_BODY)


@router.get("/history-view", response_class=HTMLResponse)
def history_view_page() -> str:
    return _layout("학습 기록", _HISTORY_BODY)
