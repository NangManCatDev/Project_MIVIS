"""
로그인 후 메인 랜딩 페이지(/home)와 학습 기록 페이지(/history-view).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse

from config.settings import settings
from ._layout_shared import TOPBAR_CSS, TOPBAR_SCRIPT, topbar_html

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
                # 튜터 채팅만 집계 (PDF 학습 대화 intention='pdf_study' 제외)
                stats["conversations"] = conn.execute(
                    "SELECT COUNT(*) AS c FROM conversations "
                    "WHERE intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study')"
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
                    "AND (intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study')) "
                    "ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if row:
                    stats["last_topic"] = row["topic"]
            except sqlite3.Error:
                pass
        finally:
            conn.close()
    return {"email": email, "stats": stats}


@router.get("/api/home/insights")
def home_insights(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """홈 인포그래픽용 집계: 단원별 숙련도, 학습 활동 히트맵, 정답률 추이, 종합."""
    email = _require_email(authorization)
    db = _student_db(email)
    out: Dict[str, Any] = {
        "units": [], "heatmap": {}, "trend": [],
        "overall": {"total_quiz": 0, "total_correct": 0, "accuracy": 0, "units_studied": 0},
    }
    if not db.exists():
        return out
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        # ① 단원별 숙련도 / ④ 취약 단원 (같은 데이터 사용)
        try:
            for r in conn.execute(
                "SELECT unit_name, study_count, quiz_count, correct_count, mastery_level "
                "FROM unit_progress ORDER BY last_updated DESC LIMIT 30"
            ).fetchall():
                qc = r["quiz_count"] or 0
                cc = r["correct_count"] or 0
                out["units"].append({
                    "unit": r["unit_name"],
                    "study_count": r["study_count"] or 0,
                    "quiz_count": qc,
                    "correct": cc,
                    "accuracy": round(cc / qc * 100) if qc else None,
                    "mastery": r["mastery_level"] or "unknown",
                })
        except sqlite3.Error:
            pass

        # ② 학습 활동 히트맵 (튜터 채팅 대화 + 퀴즈, 일별 합계, 최근 ~17주)
        # PDF 학습 대화(intention='pdf_study')는 제외 — 튜터 채팅 기반
        since = (datetime.now(timezone.utc) - timedelta(days=118)).date().isoformat()
        heat: Dict[str, int] = {}
        queries = [
            ("SELECT date(timestamp) d, COUNT(*) c FROM conversations "
             "WHERE timestamp >= ? AND (intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study')) GROUP BY d"),
            ("SELECT date(timestamp) d, COUNT(*) c FROM quiz_history "
             "WHERE timestamp >= ? GROUP BY d"),
        ]
        for q in queries:
            try:
                for r in conn.execute(q, (since,)).fetchall():
                    if r["d"]:
                        heat[r["d"]] = heat.get(r["d"], 0) + r["c"]
            except sqlite3.Error:
                pass
        out["heatmap"] = heat

        # ③ 정답률 추이 (일별, 데이터 있는 최근 14일)
        try:
            rows = conn.execute(
                "SELECT date(timestamp) d, COUNT(*) total, SUM(COALESCE(is_correct,0)) correct "
                "FROM quiz_history WHERE timestamp IS NOT NULL GROUP BY d ORDER BY d"
            ).fetchall()
            pts = [
                {"date": r["d"], "total": r["total"],
                 "accuracy": round((r["correct"] or 0) / r["total"] * 100) if r["total"] else 0}
                for r in rows if r["d"]
            ]
            out["trend"] = pts[-14:]
        except sqlite3.Error:
            pass

        # ⑤ 종합 (정답률 링 + 학습 단원 수)
        try:
            r = conn.execute(
                "SELECT COUNT(*) t, SUM(COALESCE(is_correct,0)) c FROM quiz_history"
            ).fetchone()
            t = r["t"] or 0
            c = r["c"] or 0
            us = conn.execute("SELECT COUNT(*) u FROM unit_progress").fetchone()["u"] or 0
            out["overall"] = {
                "total_quiz": t, "total_correct": c,
                "accuracy": round(c / t * 100) if t else 0, "units_studied": us,
            }
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    return out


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
                        "FROM conversations "
                        "WHERE intention IS NULL OR intention NOT IN ('pdf_study', 'textbook_study') "
                        "ORDER BY id DESC LIMIT ?",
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
{TOPBAR_CSS}
.container {{ max-width:1280px; margin:2rem auto; padding:0 1.5rem; }}
.card {{ background:#fff; border-radius:14px; padding:1.5rem; box-shadow:0 2px 8px rgba(0,0,0,0.06); }}
h1 {{ margin-top:0; }}
.toast {{ position:fixed; bottom:1.5rem; right:1.5rem; background:#1f2937; color:#fff;
         padding:0.8rem 1.3rem; border-radius:10px; box-shadow:0 4px 15px rgba(0,0,0,0.25);
         opacity:0; transition:opacity 0.2s; z-index:9999; }}
.toast.show {{ opacity:1; }}
</style>
<!-- visualize_screen 디자인 언어 적용 (override layer) -->
<link rel="stylesheet" href="/static/mivis-theme.css">
<!-- 헤더 제외 본문은 라이트(회색-흰색) 톤으로 (PDF 학습/튜터 채팅과 동일) -->
<link rel="stylesheet" href="/static/light-theme.css">
<!-- 헤더(.topbar)를 튜터 채팅과 동일하게 통일 (mivis 뒤에 로드) -->
<link rel="stylesheet" href="/static/topbar-unify.css">
</head>
<body>
{topbar_html()}
<div class="container">{body}</div>
<div class="toast" id="toast"></div>
<script>
const TOKEN = localStorage.getItem('bdi_access_token') || '';
if (!TOKEN) {{ location.href = '/chat'; }}
// 신규 학습자 게이트: 진단 미완료면 진단 페이지로
if (TOKEN) {{
  fetch('/api/diagnostic/status', {{ headers: {{ 'Authorization': 'Bearer ' + TOKEN }} }})
    .then(r => r.json())
    .then(st => {{ if (st && st.has_diagnostic === false) {{ location.href = '/diagnostic'; }} }})
    .catch(() => {{}});
}}
{TOPBAR_SCRIPT}
function authHeaders(extra) {{
  return Object.assign({{'Authorization':'Bearer '+TOKEN,'Content-Type':'application/json'}}, extra||{{}});
}}
async function api(url, opts) {{
  opts = opts || {{}};
  const headers = opts.headers || authHeaders();
  const r = await fetch(url, Object.assign({{}}, opts, {{headers}}));
  if (!r.ok) {{
    if (r.status === 401) {{  // 토큰 만료/무효 → 재로그인
      localStorage.removeItem('bdi_access_token');
      localStorage.removeItem('bdi_user_email');
      location.href = '/chat';
      return new Promise(()=>{{}});  // 리다이렉트 중 — 이후 then/catch 미실행
    }}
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
  // title="…" 속성에도 쓰인다 — 따옴표까지(빠뜨려 질문 글이 속성을 깨고 스크립트가 됐다)
  return (s==null?'':String(s)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}}
</script>
</body>
</html>"""


_HOME_BODY = r"""
<div style="text-align:center; margin-bottom:2rem;">
  <h1 style="font-size:2rem; margin-bottom:0.5rem;">🎓 BDI 학습 허브</h1>
  <p style="color:#64748b;">여기서 한 눈에 볼 수 있어요.</p>
</div>

<div class="stats-row" id="statsRow" style="display:flex; gap:1rem; margin-bottom:1.5rem; justify-content:center; flex-wrap:wrap;">
  <div class="stat"><div class="num" id="stConv">-</div><div class="lbl">누적 대화</div></div>
  <div class="stat"><div class="num" id="stQuiz">-</div><div class="lbl">퀴즈 기록</div></div>
  <div class="stat"><div class="num" id="stUnit">-</div><div class="lbl">학습 단원</div></div>
</div>

<!-- 인포그래픽 (학습 인사이트) -->
<div class="insights">
  <div class="ig-card"><h3>📊 종합 정답률</h3><div class="ig-body" id="igRing"><div class="ig-empty">불러오는 중…</div></div></div>
  <div class="ig-card"><h3>📚 단원별 숙련도</h3><div class="ig-body" id="igBars"><div class="ig-empty">불러오는 중…</div></div></div>
  <div class="ig-card"><h3>📈 정답률 추이</h3><div class="ig-body" id="igTrend"><div class="ig-empty">불러오는 중…</div></div></div>
  <div class="ig-card"><h3>🎯 취약 단원 · 복습 추천</h3><div class="ig-body" id="igWeak"><div class="ig-empty">불러오는 중…</div></div></div>
  <div class="ig-card ig-full"><h3>🟩 학습 활동 (최근 17주)</h3><div class="ig-body" id="igHeat"><div class="ig-empty">불러오는 중…</div></div></div>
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

/* ── 인포그래픽 ── */
.insights { display:grid; grid-template-columns:repeat(2,1fr); gap:1rem; margin-bottom:2rem; }
.ig-card { background:#fff !important; border:1px solid #e5e7eb !important; border-radius:14px;
           padding:1.1rem 1.25rem; box-shadow:0 1px 6px rgba(0,0,0,0.05); }
.ig-card.ig-full { grid-column:1 / -1; }
.ig-card h3 { margin:0 0 0.85rem; font-size:0.95rem; color:#1f2937 !important; }
.ig-body { min-height:60px; }
.ig-empty { color:#94a3b8; font-size:0.85rem; text-align:center; padding:1.5rem 0; }
/* 종합 정답률 링 */
#igRing { display:flex; flex-direction:column; align-items:center; gap:0.4rem; }
.ring-sub { font-size:0.8rem; color:#64748b; }
/* 단원별 막대 */
.bar-row { display:flex; align-items:center; gap:0.6rem; margin:0.4rem 0; font-size:0.82rem; }
.bar-name { width:120px; flex-shrink:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; color:#1f2937; }
.bar-track { flex:1; height:14px; background:#eef2f7; border-radius:7px; overflow:hidden; }
.bar-fill { height:100%; border-radius:7px; transition:width 0.5s; }
.bar-val { width:64px; flex-shrink:0; text-align:right; color:#475569; font-variant-numeric:tabular-nums; }
/* 취약 단원 */
.weak-row { display:flex; align-items:center; justify-content:space-between; gap:0.5rem;
            padding:0.55rem 0.7rem; border:1px solid #fde0e0; background:#fff7f7; border-radius:10px; margin-bottom:0.5rem; }
.weak-name { font-weight:600; font-size:0.88rem; color:#1f2937; }
.weak-acc { font-size:0.76rem; color:#b91c1c; margin-top:0.15rem; }
.weak-go { flex-shrink:0; font-size:0.8rem; font-weight:600; color:#667eea; text-decoration:none; }
.weak-go:hover { text-decoration:underline; }
/* 정답률 추이 라인 */
#igTrend svg { width:100%; height:auto; display:block; }
/* 학습 활동 히트맵 */
.heat-grid { display:grid; grid-template-rows:repeat(7,13px); grid-auto-flow:column; grid-auto-columns:13px; gap:3px; }
.heat-cell { width:13px; height:13px; border-radius:3px; }
.heat-legend { display:flex; align-items:center; gap:4px; font-size:0.72rem; color:#94a3b8; margin-top:0.7rem; justify-content:flex-end; }
.heat-legend span { width:12px; height:12px; border-radius:3px; display:inline-block; }
</style>
<script>
// ── 인포그래픽 ──
const MASTERY = {
  excellent:{c:'#10b981', t:'우수'}, good:{c:'#3b82f6', t:'양호'},
  fair:{c:'#f59e0b', t:'보통'}, weak:{c:'#ef4444', t:'취약'}, unknown:{c:'#cbd5e1', t:'미평가'}
};
function igEmpty(el, msg) { document.getElementById(el).innerHTML = '<div class="ig-empty">' + msg + '</div>'; }

// ⑤ 종합 정답률 링
function renderRing(o) {
  const acc = o.accuracy || 0, R = 52, C = 2 * Math.PI * R, off = C * (1 - acc / 100);
  document.getElementById('igRing').innerHTML =
    '<svg viewBox="0 0 130 130" width="130" height="130">' +
      '<circle cx="65" cy="65" r="' + R + '" fill="none" stroke="#eef2f7" stroke-width="12"/>' +
      '<circle cx="65" cy="65" r="' + R + '" fill="none" stroke="#667eea" stroke-width="12" stroke-linecap="round"' +
        ' stroke-dasharray="' + C.toFixed(1) + '" stroke-dashoffset="' + off.toFixed(1) + '" transform="rotate(-90 65 65)"/>' +
      '<text x="65" y="63" text-anchor="middle" font-size="26" font-weight="700" fill="#1f2937">' + acc + '%</text>' +
      '<text x="65" y="83" text-anchor="middle" font-size="11" fill="#64748b">정답률</text>' +
    '</svg>' +
    '<div class="ring-sub">총 ' + (o.total_quiz || 0) + '문제 · 학습 단원 ' + (o.units_studied || 0) + '개</div>';
}

// ① 단원별 숙련도 (가로 막대)
function renderBars(units) {
  const list = (units || []).filter(u => u.quiz_count > 0 || u.study_count > 0).slice(0, 8);
  if (!list.length) { igEmpty('igBars', '아직 학습한 단원이 없습니다.'); return; }
  document.getElementById('igBars').innerHTML = list.map(u => {
    const m = MASTERY[u.mastery] || MASTERY.unknown;
    const pct = u.accuracy == null ? 0 : u.accuracy;
    const val = u.accuracy == null ? ('학습 ' + u.study_count + '회') : (u.accuracy + '%');
    return '<div class="bar-row">' +
      '<div class="bar-name" title="' + escapeHtml(u.unit) + '">' + escapeHtml(u.unit) + '</div>' +
      '<div class="bar-track"><div class="bar-fill" style="width:' + Math.max(pct, 3) + '%; background:' + m.c + '"></div></div>' +
      '<div class="bar-val">' + val + '</div>' +
    '</div>';
  }).join('');
}

// ③ 정답률 추이 (SVG 라인)
function renderTrend(pts) {
  pts = pts || [];
  if (!pts.length) { igEmpty('igTrend', '퀴즈를 풀면 정답률 추이가 표시됩니다.'); return; }
  const W = 360, H = 150, pad = 26, n = pts.length;
  const xs = i => n <= 1 ? W / 2 : pad + i * (W - 2 * pad) / (n - 1);
  const ys = v => (H - pad) - (v / 100) * (H - 2 * pad);
  const grid = [0, 50, 100].map(v =>
    '<line x1="' + pad + '" y1="' + ys(v).toFixed(1) + '" x2="' + (W - pad) + '" y2="' + ys(v).toFixed(1) + '" stroke="#eef2f7"/>' +
    '<text x="' + (pad - 6) + '" y="' + (ys(v) + 3).toFixed(1) + '" text-anchor="end" font-size="9" fill="#94a3b8">' + v + '</text>'
  ).join('');
  const path = pts.map((p, i) => (i ? 'L' : 'M') + xs(i).toFixed(1) + ' ' + ys(p.accuracy).toFixed(1)).join(' ');
  const dots = pts.map((p, i) =>
    '<circle cx="' + xs(i).toFixed(1) + '" cy="' + ys(p.accuracy).toFixed(1) + '" r="3.5" fill="#667eea">' +
    '<title>' + p.date + ' · ' + p.accuracy + '% (' + p.total + '문제)</title></circle>'
  ).join('');
  document.getElementById('igTrend').innerHTML =
    '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">' +
    grid + '<path d="' + path + '" fill="none" stroke="#667eea" stroke-width="2.5"/>' + dots + '</svg>';
}

// ④ 취약 단원 Top 3
function renderWeak(units) {
  const weak = (units || []).filter(u => u.accuracy != null)
    .sort((a, b) => a.accuracy - b.accuracy).slice(0, 3);
  if (!weak.length) { igEmpty('igWeak', '퀴즈를 풀면 취약 단원이 표시됩니다.'); return; }
  document.getElementById('igWeak').innerHTML = weak.map(u =>
    '<div class="weak-row"><div>' +
      '<div class="weak-name">' + escapeHtml(u.unit) + '</div>' +
      '<div class="weak-acc">정답률 ' + u.accuracy + '% (' + u.correct + '/' + u.quiz_count + ')</div>' +
    '</div><a class="weak-go" href="/chat">복습 →</a></div>'
  ).join('');
}

// ② 학습 활동 히트맵 (최근 17주)
function renderHeat(map) {
  map = map || {};
  const WEEKS = 17, days = WEEKS * 7, now = new Date();
  // 백엔드 date(timestamp)가 UTC 기준이므로 키도 UTC로 맞춤
  const base = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const cells = []; let max = 1;
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(base - i * 86400000);
    const key = d.toISOString().slice(0, 10);
    const c = map[key] || 0; if (c > max) max = c;
    cells.push({ key: key, c: c, dow: d.getUTCDay() });
  }
  const color = c => c === 0 ? '#eef1f5'
    : c <= Math.ceil(max * 0.25) ? '#c7d2fe'
    : c <= Math.ceil(max * 0.5) ? '#a5b4fc'
    : c <= Math.ceil(max * 0.75) ? '#818cf8' : '#667eea';
  let html = '<div class="heat-grid">';
  for (let p = 0; p < cells[0].dow; p++) html += '<span class="heat-cell" style="background:transparent"></span>';
  cells.forEach(c => html += '<span class="heat-cell" style="background:' + color(c.c) + '" title="' + c.key + ' · ' + c.c + '건"></span>');
  html += '</div><div class="heat-legend">적음 <span style="background:#eef1f5"></span><span style="background:#c7d2fe"></span><span style="background:#a5b4fc"></span><span style="background:#818cf8"></span><span style="background:#667eea"></span> 많음</div>';
  document.getElementById('igHeat').innerHTML = html;
}

// 도우미(api/toast/escapeHtml)는 _layout 의 뒤쪽 <script>에서 정의되므로,
// DOMContentLoaded 이후(=모든 인라인 스크립트 실행 후)에 호출해야 한다.
document.addEventListener('DOMContentLoaded', function () {
  api('/api/home/summary').then(d => {
    document.getElementById('stConv').textContent = d.stats.conversations || 0;
    document.getElementById('stQuiz').textContent = d.stats.quizzes || 0;
    document.getElementById('stUnit').textContent = d.stats.units_studied || 0;
  }).catch(e => toast('요약 로드 실패: ' + e.message));

  api('/api/home/insights').then(o => {
    renderRing(o.overall || {});
    renderBars(o.units);
    renderTrend(o.trend);
    renderWeak(o.units);
    renderHeat(o.heatmap);
  }).catch(e => {
    ['igRing','igBars','igTrend','igWeak','igHeat'].forEach(id => igEmpty(id, '데이터를 불러오지 못했습니다.'));
  });
});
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
// api/escapeHtml/toast 는 _layout 뒤쪽 <script>에서 정의되므로 DOMContentLoaded 이후 호출
document.addEventListener('DOMContentLoaded', function () {
  api('/api/history/recent?limit=100').then(d => {
    document.getElementById('tab-conv').innerHTML = renderConv(d.conversations || []);
    document.getElementById('tab-quiz').innerHTML = renderQuiz(d.quizzes || []);
    document.getElementById('tab-unit').innerHTML = renderUnit(d.units || []);
  }).catch(e => toast('로드 실패: '+ e.message));
});
</script>
"""


@router.get("/home", response_class=HTMLResponse)
def home_page() -> str:
    return _layout("홈", _HOME_BODY)


@router.get("/history-view", response_class=HTMLResponse)
def history_view_page() -> str:
    return _layout("학습 기록", _HISTORY_BODY)
