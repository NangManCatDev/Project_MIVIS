"""초기 진단 테스트 + 목표(Desire) 입력 라우트 (우선순위 1).

- 진단: 50문항(한능검 출제 비율 가중), 실전(타이머)/수준측정(중단·재개) 모드.
- 채점: 객관식 결정론적 매칭, 주관식 LLM 채점(grade.txt). 단원 숙련도 + Wilson 95% CI.
- 결과: 사용자엔 예상 급수(1~6/미달), 내부엔 단원 숙련도·오개념(Belief) 영속.
- 목표: 진단 직후 목표 급수 + 선택 시험일을 받아 Belief 에 패치.

순환 import 회피를 위해 chat_ui 헬퍼는 함수 내부에서 지연 import 한다.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from ._layout_shared import TOPBAR_CSS, TOPBAR_SCRIPT, topbar_html

logger = logging.getLogger(__name__)
router = APIRouter()

# 한능검 출제 비율 가중(근현대사 5·6·7 = 23). 합계 50.
DIAG_DISTRIBUTION = {1: 5, 2: 7, 3: 7, 4: 8, 5: 8, 6: 8, 7: 7}
DIAG_TIME_LIMITS = {"simhwa": 80 * 60, "gibon": 70 * 60}  # 실전 전용(초)
# 실전 마감 뒤에도 답안을 받아 주는 여유(초) — 시간 종료 순간의 마지막 자동 저장이 네트워크를 건너오는 몫.
DIAG_LATE_GRACE_S = 30
UNIT_NAMES = {
    1: "선사시대와 국가의 형성", 2: "고대 국가의 발전", 3: "고려의 성립과 변천",
    4: "조선의 성립과 발전", 5: "국제 질서의 변동과 근대 국가 수립 운동",
    6: "일제 강점과 민족 운동의 전개", 7: "대한민국의 발전",
}
_CIRCLED = {"①": 1, "②": 2, "③": 3, "④": 4, "⑤": 5}


# ── 인증 / DB ────────────────────────────────────────────────────
def _require_email(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    token = authorization.split(" ", 1)[1]
    from interface.chat_ui import get_email_from_token  # type: ignore
    email = get_email_from_token(token)
    if not email:
        raise HTTPException(status_code=401, detail="유효하지 않은 토큰입니다.")
    return email


def _conn(email: str):
    from interface.chat_ui import get_student_db_connection, init_student_db  # type: ignore
    init_student_db(email)  # idempotent — 진단 테이블 보장
    return get_student_db_connection(email)


# ── 실전 시간(서버 시계) ─────────────────────────────────────────
# 실전 모드 시간 제한을 클라이언트가 보낸 elapsed_s 로만 지켰다 — 탭을 닫고 한 시간 뒤 '이어서 풀기'를 하면
# 마지막 자동 저장 시점부터 타이머가 다시 갔고, 시간이 지난 뒤 제출해도 받아 줬다(감사).
# 이제 경과는 started_at 부터 서버가 잰다(실전은 일시정지가 없다). 마감+여유 뒤의 답안은 받지 않고,
# 제출하면 시간 안에 저장된 답안으로만 채점한다.
def _parse_ts(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _real_timing(started_at: Optional[str], time_limit_s: Optional[int],
                 now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """실전 세션의 서버 기준 시간. 시간 제한이 없으면(수준측정) None.
    elapsed_s 는 마감에서 멈춘 값, late 는 마감+여유를 넘겼는가."""
    if not time_limit_s:
        return None
    limit = int(time_limit_s)
    start = _parse_ts(started_at)
    now = now or datetime.now(timezone.utc)
    raw = max(0, int((now - start).total_seconds())) if start else limit   # 시작 시각이 없으면 끝난 것으로
    return {"elapsed_s": min(raw, limit), "remaining_s": max(0, limit - raw),
            "expired": raw >= limit, "late": raw > limit + DIAG_LATE_GRACE_S}


# ── 채점 유틸 ────────────────────────────────────────────────────
def _choice_num(s: Optional[str]) -> Optional[int]:
    if not s:
        return None
    t = str(s).strip()
    for ch, n in _CIRCLED.items():
        if ch in t:
            return n
    m = re.match(r"\s*(\d)", t)
    if m:
        d = int(m.group(1))
        if 1 <= d <= 5:
            return d
    return None


def _wilson(n_correct: int, n: int, z: float = 1.96) -> tuple[float, float, float]:
    """(점추정%, CI하한%, CI상한%) — 표본이 작아도 정직한 구간."""
    if n <= 0:
        return (0.0, 0.0, 0.0)
    p = n_correct / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = (z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)) / denom
    low = max(0.0, center - margin) * 100
    high = min(1.0, center + margin) * 100
    return (round(p * 100, 1), round(low, 1), round(high, 1))


def _estimate_grade(level: str, raw: float) -> int:
    """실제 한능검 컷(80/70/60). 심화→1·2·3급, 기본→4·5·6급, 미만은 0(미달)."""
    if level == "simhwa":
        if raw >= 80: return 1
        if raw >= 70: return 2
        if raw >= 60: return 3
        return 0
    if raw >= 80: return 4
    if raw >= 70: return 5
    if raw >= 60: return 6
    return 0


def _client_questions(questions: List[dict]) -> List[dict]:
    """정답/해설 제거한 클라이언트 노출용 문항."""
    return [
        {"idx": q.get("idx"), "unit_id": q.get("unit_id"),
         "type": q.get("type", "objective"), "question": q.get("question", ""),
         "options": q.get("options") or []}
        for q in questions
    ]


# ── 요청 모델 ────────────────────────────────────────────────────
class DiagStartInput(BaseModel):
    mode: str = "real"      # 'real'(실전) | 'measure'(수준측정)
    level: str = "simhwa"   # 'simhwa'(심화) | 'gibon'(기본)


class DiagAnswerInput(BaseModel):
    session_id: int
    answers: Dict[str, str] = {}
    elapsed_s: Optional[int] = None
    pause: bool = False


class DiagFinishInput(BaseModel):
    session_id: int


class GoalInput(BaseModel):
    target_grade: int
    exam_date: Optional[str] = None


# ── 엔드포인트 ───────────────────────────────────────────────────
@router.post("/api/diagnostic/start")
def diagnostic_start(data: DiagStartInput, authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    mode = data.mode if data.mode in ("real", "measure") else "real"
    level = data.level if data.level in ("simhwa", "gibon") else "simhwa"

    from interface.chat_ui import _get_prompt_orchestrator  # type: ignore
    orch = _get_prompt_orchestrator()
    questions = orch.generate_diagnostic(DIAG_DISTRIBUTION, level)
    if not questions:
        raise HTTPException(status_code=500, detail="진단 문항 생성에 실패했습니다. 잠시 후 다시 시도해주세요.")

    time_limit = DIAG_TIME_LIMITS[level] if mode == "real" else None
    now = datetime.now(timezone.utc).isoformat()
    conn = _conn(email)
    try:
        cur = conn.execute(
            """INSERT INTO diagnostic_sessions
               (mode, level, status, questions, answers, time_limit_s, started_at, elapsed_s, last_updated)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (mode, level, "in_progress", json.dumps(questions, ensure_ascii=False),
             "{}", time_limit, now, 0, now),
        )
        conn.commit()
        session_id = cur.lastrowid
    finally:
        conn.close()

    return {"session_id": session_id, "mode": mode, "level": level,
            "time_limit_s": time_limit, "questions": _client_questions(questions)}


@router.post("/api/diagnostic/answer")
def diagnostic_answer(data: DiagAnswerInput, authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    now = datetime.now(timezone.utc).isoformat()
    conn = _conn(email)
    try:
        row = conn.execute(
            "SELECT status, mode, answers, time_limit_s, started_at FROM diagnostic_sessions WHERE id=?",
            (data.session_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="진단 세션을 찾을 수 없습니다.")
        if row["status"] == "completed":
            raise HTTPException(status_code=400, detail="이미 종료된 진단입니다.")
        timing = _real_timing(row["started_at"], row["time_limit_s"])
        if timing and timing["late"]:
            raise HTTPException(status_code=409, detail="시험 시간이 끝나 더 이상 답안을 받지 않습니다. "
                                                         "제출하면 시간 안에 저장된 답안으로 채점합니다.")

        saved = json.loads(row["answers"] or "{}")
        saved.update({str(k): v for k, v in (data.answers or {}).items()})
        status = "paused" if (data.pause and row["mode"] == "measure") else "in_progress"

        fields = ["answers=?", "status=?", "last_updated=?"]
        params: List[Any] = [json.dumps(saved, ensure_ascii=False), status, now]
        if timing:
            fields.append("elapsed_s=?")          # 실전: 클라이언트 값이 아니라 서버 시계
            params.append(timing["elapsed_s"])
        elif data.elapsed_s is not None:
            fields.append("elapsed_s=?")
            params.append(int(data.elapsed_s))
        params.append(data.session_id)
        conn.execute(f"UPDATE diagnostic_sessions SET {', '.join(fields)} WHERE id=?", params)
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "saved": len(saved), "status": status}


@router.post("/api/diagnostic/finish")
def diagnostic_finish(data: DiagFinishInput, authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    now = datetime.now(timezone.utc).isoformat()
    conn = _conn(email)
    try:
        row = conn.execute(
            "SELECT level, questions, answers, time_limit_s, started_at, elapsed_s "
            "FROM diagnostic_sessions WHERE id=?",
            (data.session_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="진단 세션을 찾을 수 없습니다.")
        # 실전: 늦은 제출도 받되 채점은 저장된(=마감 전에 받은) 답안으로만 — 마감 뒤 답안은 /answer 가 거절했다.
        timing = _real_timing(row["started_at"], row["time_limit_s"])
        timed_out = bool(timing and timing["late"])
        final_elapsed = timing["elapsed_s"] if timing else (row["elapsed_s"] or 0)
        level = row["level"]
        questions = json.loads(row["questions"] or "[]")
        answers = json.loads(row["answers"] or "{}")

        from interface.chat_ui import _get_prompt_orchestrator  # type: ignore
        orch = _get_prompt_orchestrator()

        per_unit: Dict[int, Dict[str, int]] = {}
        wrong_items: List[dict] = []
        for q in questions:
            uid = int(q.get("unit_id") or 0)
            idx = str(q.get("idx"))
            ua = (answers.get(idx) or "").strip()
            model = q.get("answer", "")
            is_correct = False
            if q.get("type") == "subjective":
                if ua:
                    g = orch.grade(q.get("question", ""), model, ua, unit_id=uid or None)
                    is_correct = float(g.get("score", 0) or 0) >= 0.7
            else:
                un, cn = _choice_num(ua), _choice_num(model)
                if un is not None and cn is not None:
                    is_correct = (un == cn)
                elif ua and model:
                    is_correct = ua.strip() == model.strip()
            agg = per_unit.setdefault(uid, {"n": 0, "c": 0})
            agg["n"] += 1
            if is_correct:
                agg["c"] += 1
            else:
                wrong_items.append({"unit_id": uid, "question": q.get("question", ""),
                                    "user_answer": ua, "correct_answer": model,
                                    "q_type": q.get("type", "objective"),
                                    "misconception": q.get("explanation", "")})

        total_n = sum(a["n"] for a in per_unit.values())
        total_c = sum(a["c"] for a in per_unit.values())
        raw_score = round(total_c / total_n * 100, 1) if total_n else 0.0
        est_grade = _estimate_grade(level, raw_score)

        units_out: List[dict] = []
        unit_mastery: Dict[int, float] = {}
        # 기존 동일 세션 결과 정리 후 재기록
        conn.execute("DELETE FROM diagnostic_mastery WHERE session_id=?", (data.session_id,))
        conn.execute("DELETE FROM misconception_map WHERE session_id=?", (data.session_id,))
        for uid in sorted(per_unit):
            a = per_unit[uid]
            mastery, low, high = _wilson(a["c"], a["n"])
            unit_mastery[uid] = mastery
            conn.execute(
                """INSERT INTO diagnostic_mastery
                   (session_id, unit_id, n_items, n_correct, mastery, ci_low, ci_high, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (data.session_id, uid, a["n"], a["c"], mastery, low, high, now),
            )
            units_out.append({"unit_id": uid, "unit_name": UNIT_NAMES.get(uid, ""),
                              "n_items": a["n"], "n_correct": a["c"],
                              "mastery": mastery, "ci_low": low, "ci_high": high})
        for w in wrong_items:
            conn.execute(
                """INSERT INTO misconception_map
                   (session_id, unit_id, question, user_answer, correct_answer, q_type, misconception, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (data.session_id, w["unit_id"], w["question"], w["user_answer"],
                 w["correct_answer"], w["q_type"], w["misconception"], now),
            )

        conn.execute(
            """UPDATE diagnostic_sessions
               SET status='completed', finished_at=?, est_grade=?, raw_score=?, answers=?, elapsed_s=?,
                   last_updated=?
               WHERE id=?""",
            (now, est_grade, raw_score, json.dumps(answers, ensure_ascii=False), final_elapsed, now,
             data.session_id),
        )
        conn.commit()

        # ── Belief 초기화(영속) ──
        weak_units = sorted(u for u, m in unit_mastery.items() if m < 50)
        misconceptions = [f"{uid}단원 약점({per_unit[uid]['n'] - per_unit[uid]['c']}문항 오답)"
                          for uid in weak_units]
        from prompt_bdi.state import BeliefState  # type: ignore
        from prompt_bdi import belief_store  # type: ignore
        b = belief_store.load_belief(conn) or BeliefState()
        b.diagnosed = True
        b.unit_mastery = dict(unit_mastery)
        b.weak_units = list(weak_units)
        b.misconceptions = misconceptions
        belief_store.save_belief(conn, b)
    finally:
        conn.close()

    # 다음 /ask 가 DB 에서 새 Belief 를 로드하도록 인메모리 캐시 무효화
    try:
        import interface.chat_ui as cui  # type: ignore
        cui._prompt_beliefs.pop(email, None)
    except Exception:
        pass

    return {"est_grade": est_grade, "raw_score": raw_score, "units": units_out,
            "weak_units": weak_units, "misconceptions": misconceptions,
            "timed_out": timed_out, "elapsed_s": final_elapsed}


@router.get("/api/diagnostic/status")
def diagnostic_status(authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    conn = _conn(email)
    try:
        done = conn.execute(
            "SELECT COUNT(*) AS c FROM diagnostic_sessions WHERE status='completed'"
        ).fetchone()["c"]
        goal = conn.execute(
            "SELECT COUNT(*) AS c FROM student_goals WHERE status='active'"
        ).fetchone()["c"]
        active = conn.execute(
            "SELECT id, mode, level, status, time_limit_s, elapsed_s, started_at "
            "FROM diagnostic_sessions WHERE status IN ('in_progress','paused') "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        active_session = None
        if active:
            active_session = dict(active)
            timing = _real_timing(active_session.pop("started_at"), active_session["time_limit_s"])
            if timing:
                active_session.update(elapsed_s=timing["elapsed_s"], remaining_s=timing["remaining_s"],
                                      expired=timing["expired"])
    finally:
        conn.close()
    return {"has_diagnostic": done > 0, "has_goal": goal > 0, "active_session": active_session}


@router.get("/api/diagnostic/resume")
def diagnostic_resume(session_id: int, authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    conn = _conn(email)
    try:
        row = conn.execute(
            "SELECT mode, level, status, questions, answers, time_limit_s, elapsed_s, started_at "
            "FROM diagnostic_sessions WHERE id=?", (session_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="진단 세션을 찾을 수 없습니다.")
        if row["status"] not in ("in_progress", "paused"):
            raise HTTPException(status_code=400, detail="재개할 수 없는 세션입니다.")
        questions = json.loads(row["questions"] or "[]")
        answers = json.loads(row["answers"] or "{}")
    finally:
        conn.close()
    # 실전은 실제로 흐른 시간부터 이어 간다(마지막 자동 저장 시점이 아니라). 이미 끝났으면 expired.
    timing = _real_timing(row["started_at"], row["time_limit_s"])
    elapsed = timing["elapsed_s"] if timing else row["elapsed_s"]
    return {"session_id": session_id, "mode": row["mode"], "level": row["level"],
            "time_limit_s": row["time_limit_s"], "elapsed_s": elapsed,
            "remaining_s": (timing["remaining_s"] if timing else None),
            "expired": bool(timing and timing["expired"]),
            "answers": answers, "questions": _client_questions(questions)}


@router.post("/api/goal")
def set_goal(data: GoalInput, authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    if not (1 <= int(data.target_grade) <= 6):
        raise HTTPException(status_code=400, detail="목표 급수는 1~6급이어야 합니다.")
    now = datetime.now(timezone.utc).isoformat()
    conn = _conn(email)
    try:
        conn.execute("UPDATE student_goals SET status='archived', updated_at=? WHERE status='active'", (now,))
        conn.execute(
            """INSERT INTO student_goals (target_grade, exam_date, status, created_at, updated_at)
               VALUES (?,?, 'active', ?, ?)""",
            (int(data.target_grade), data.exam_date, now, now),
        )
        conn.commit()
        from prompt_bdi.state import BeliefState  # type: ignore
        from prompt_bdi import belief_store  # type: ignore
        b = belief_store.load_belief(conn) or BeliefState()
        b.target_grade = int(data.target_grade)
        b.exam_date = data.exam_date
        belief_store.save_belief(conn, b)
    finally:
        conn.close()
    try:
        import interface.chat_ui as cui  # type: ignore
        cui._prompt_beliefs.pop(email, None)
    except Exception:
        pass
    return {"ok": True}


@router.get("/api/goal")
def get_goal(authorization: Optional[str] = Header(None)):
    email = _require_email(authorization)
    conn = _conn(email)
    try:
        row = conn.execute(
            "SELECT target_grade, exam_date, status FROM student_goals "
            "WHERE status='active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else {}


# ── 페이지 ───────────────────────────────────────────────────────
def _layout(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>{title} · BDI Tutor</title>
<style>
* {{ box-sizing: border-box; }}
body {{ margin:0; font-family:'Segoe UI','Malgun Gothic',sans-serif;
       background:linear-gradient(135deg,#f5f7fb 0%,#eef2ff 100%); color:#1f2937; min-height:100vh; }}
{TOPBAR_CSS}
.container {{ max-width:920px; margin:1.5rem auto; padding:0 1.25rem; }}
.card {{ background:#fff; border-radius:14px; padding:1.6rem; box-shadow:0 2px 8px rgba(0,0,0,0.06); }}
h1 {{ margin-top:0; }}
.btn {{ background:#667eea; color:#fff; border:none; border-radius:10px; padding:0.7rem 1.4rem;
       font-size:1rem; cursor:pointer; }}
.btn:disabled {{ opacity:0.5; cursor:default; }}
.btn.sec {{ background:#e5e7eb; color:#1f2937; }}
.seg {{ display:inline-flex; border:1px solid #d1d5db; border-radius:10px; overflow:hidden; }}
.seg button {{ background:#fff; border:none; padding:0.6rem 1.1rem; cursor:pointer; }}
.seg button.on {{ background:#667eea; color:#fff; }}
.opt {{ display:block; border:1px solid #d1d5db; border-radius:10px; padding:0.7rem 0.9rem;
       margin:0.4rem 0; cursor:pointer; }}
.opt.sel {{ border-color:#667eea; background:#eef2ff; }}
.toast {{ position:fixed; bottom:1.5rem; right:1.5rem; background:#1f2937; color:#fff;
         padding:0.8rem 1.3rem; border-radius:10px; opacity:0; transition:opacity 0.2s; z-index:9999; }}
.toast.show {{ opacity:1; }}
.grid-nav {{ display:flex; flex-wrap:wrap; gap:4px; margin-top:1rem; }}
.gn {{ width:30px; height:30px; border:1px solid #d1d5db; border-radius:6px; background:#fff;
      font-size:0.78rem; cursor:pointer; }}
.gn.ans {{ background:#c7d2fe; border-color:#818cf8; }}
.gn.cur {{ outline:2px solid #667eea; }}
.bar {{ height:14px; background:#e5e7eb; border-radius:7px; overflow:hidden; }}
.bar > span {{ display:block; height:100%; background:#667eea; }}
.timer {{ font-weight:700; color:#dc2626; }}
</style>
<link rel="stylesheet" href="/static/mivis-theme.css">
<link rel="stylesheet" href="/static/light-theme.css">
<link rel="stylesheet" href="/static/topbar-unify.css">
</head>
<body>
{topbar_html()}
<div class="container">{body}</div>
<div class="toast" id="toast"></div>
<script>
const TOKEN = localStorage.getItem('bdi_access_token') || '';
if (!TOKEN) {{ location.href = '/chat'; }}
{TOPBAR_SCRIPT}
function authHeaders(extra) {{
  return Object.assign({{'Authorization':'Bearer '+TOKEN,'Content-Type':'application/json'}}, extra||{{}});
}}
async function api(url, opts) {{
  opts = opts || {{}};
  const r = await fetch(url, Object.assign({{}}, opts, {{headers: opts.headers||authHeaders()}}));
  if (!r.ok) {{
    if (r.status === 401) {{ localStorage.removeItem('bdi_access_token'); location.href='/chat'; return new Promise(()=>{{}}); }}
    const err = await r.json().catch(()=>({{detail:r.statusText}}));
    throw new Error(err.detail || r.statusText);
  }}
  return r.json();
}}
function toast(msg) {{ const t=document.getElementById('toast'); t.textContent=msg; t.classList.add('show'); setTimeout(()=>t.classList.remove('show'),2500); }}
function escapeHtml(s) {{ return (s==null?'':String(s)).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;'); }}
</script>
{_PAGE_SCRIPT}
</body>
</html>"""


_DIAG_BODY = """
<style>
.run-head{position:sticky;top:0;background:#fff;display:flex;justify-content:space-between;align-items:center;padding:0.7rem 0;border-bottom:1px solid #eef1f5;margin-bottom:0.5rem;z-index:5;}
.q-card{border:1px solid #e5e7eb;border-radius:12px;padding:0.9rem 1.05rem;margin:0.8rem 0;}
.q-card .q-no{font-weight:700;}
.q-card .q-unit{color:#667eea;font-size:0.8rem;margin-left:0.35rem;}
.q-card .q-text{font-size:1.02rem;font-weight:600;margin:0.35rem 0 0.7rem;white-space:pre-wrap;}
.q-card.answered{border-color:#a5b4fc;background:#fafbff;}
.submit-bar{position:sticky;bottom:0;background:#fff;padding:0.85rem 0 0.2rem;border-top:1px solid #eef1f5;display:flex;justify-content:flex-end;align-items:center;gap:0.8rem;margin-top:0.8rem;}
</style>
<div id="screen-intro" class="card">
  <h1>📋 초기 진단평가</h1>
  <p style="color:#64748b;">50문항으로 단원별 실력을 측정해 학습을 개인화합니다. 정답을 모르면 비워두거나 '모름'이라고 적어도 됩니다.</p>
  <div id="introNote" style="margin:0.5rem 0 1rem; color:#b45309;"></div>
  <div style="margin:1rem 0;">
    <div style="margin-bottom:0.4rem; font-weight:600;">난이도</div>
    <div class="seg" id="segLevel">
      <button data-v="simhwa" class="on">심화 (1·2·3급)</button>
      <button data-v="gibon">기본 (4·5·6급)</button>
    </div>
  </div>
  <div id="modeBox" style="margin:1rem 0;">
    <div style="margin-bottom:0.4rem; font-weight:600;">모드</div>
    <div class="seg" id="segMode">
      <button data-v="real" class="on">실전 (시간제한)</button>
      <button data-v="measure">수준측정 (중단·재개)</button>
    </div>
  </div>
  <div id="resumeBox" style="display:none; margin:1rem 0; padding:0.8rem; background:#fef9c3; border-radius:10px;">
    진행 중이던 진단이 있습니다.
    <button class="btn sec" id="btnResume" style="margin-left:0.5rem;">이어서 풀기</button>
  </div>
  <button class="btn" id="btnStart">진단 시작</button>
</div>

<div id="screen-run" class="card" style="display:none;">
  <div class="run-head">
    <div id="runProgress" style="font-weight:600;"></div>
    <div><span id="timer" class="timer"></span>
      <button class="btn sec" id="btnPause" style="display:none; margin-left:0.6rem;">일시정지</button>
    </div>
  </div>
  <div id="qList"></div>
  <div class="submit-bar">
    <span id="submitHint" style="color:#94a3b8; font-size:0.85rem;"></span>
    <button class="btn" id="btnSubmit">제출하고 채점</button>
  </div>
</div>

<div id="screen-result" class="card" style="display:none;">
  <h1>📊 진단 결과</h1>
  <div id="gradeBox" style="text-align:center; margin:1rem 0;"></div>
  <div id="unitBars"></div>
  <hr style="margin:1.5rem 0; border:none; border-top:1px solid #e5e7eb;">
  <h2 style="margin-top:0;">🎯 목표 설정</h2>
  <p style="color:#64748b;">목표 급수를 정하면 튜터가 그에 맞춰 학습을 이끕니다.</p>
  <div style="margin:0.8rem 0;">
    <label style="font-weight:600;">목표 급수 </label>
    <select id="goalGrade" style="padding:0.5rem; border-radius:8px; border:1px solid #d1d5db;">
      <option value="1">1급</option><option value="2">2급</option><option value="3" selected>3급</option>
      <option value="4">4급</option><option value="5">5급</option><option value="6">6급</option>
    </select>
  </div>
  <div style="margin:0.8rem 0;">
    <label style="font-weight:600;">시험일 (선택) </label>
    <input type="date" id="goalDate" style="padding:0.5rem; border-radius:8px; border:1px solid #d1d5db;">
  </div>
  <button class="btn" id="btnGoal">목표 저장하고 학습 시작 →</button>
</div>
"""

_PAGE_SCRIPT = r"""<script>
document.addEventListener('DOMContentLoaded', function () {
  const S = { mode:'real', level:'simhwa', sessionId:null, questions:[], answers:{}, cur:0,
              timeLimit:null, remaining:null, timerId:null, autosaveId:null, firstTime:true };
  const $ = (id) => document.getElementById(id);
  const show = (name) => { ['intro','run','result'].forEach(s => $('screen-'+s).style.display = (s===name?'block':'none')); };

  function seg(boxId, onPick) {
    const box = $(boxId);
    box.querySelectorAll('button').forEach(b => b.onclick = () => {
      box.querySelectorAll('button').forEach(x => x.classList.remove('on'));
      b.classList.add('on'); onPick(b.dataset.v);
    });
  }
  seg('segLevel', v => S.level = v);
  seg('segMode', v => S.mode = v);

  // 진입: 상태 확인 → 첫 사용자면 실전 강제, 진행 중 세션이면 이어풀기 제공
  api('/api/diagnostic/status').then(st => {
    S.firstTime = !st.has_diagnostic;
    if (S.firstTime) {
      $('modeBox').style.display = 'none';   // 첫 진단은 실전 강제(명세)
      $('introNote').textContent = '신규 학습자는 실전(시간제한) 모드로 진행합니다.';
    } else {
      $('introNote').textContent = '재진단입니다. 수준측정 모드는 중단·재개가 가능합니다.';
    }
    if (st.active_session) {
      S.resumeId = st.active_session.id;
      $('resumeBox').style.display = 'block';
    }
  }).catch(e => toast(e.message));

  $('btnResume').onclick = () => doResume(S.resumeId);
  $('btnStart').onclick = startTest;
  $('btnPause').onclick = pause;
  $('btnSubmit').onclick = () => { if (confirm('제출하고 채점할까요? 제출 후에는 수정할 수 없습니다.')) submit(); };
  $('btnGoal').onclick = saveGoal;

  async function startTest() {
    $('btnStart').disabled = true; $('btnStart').textContent = '문항 생성 중… (수십 초 걸릴 수 있어요)';
    try {
      const mode = S.firstTime ? 'real' : S.mode;
      const r = await api('/api/diagnostic/start', { method:'POST', body: JSON.stringify({ mode, level: S.level }) });
      initRun(r);
    } catch (e) { toast(e.message); $('btnStart').disabled = false; $('btnStart').textContent = '진단 시작'; }
  }

  async function doResume(id) {
    try { const r = await api('/api/diagnostic/resume?session_id=' + id); initRun(r, r.answers, r.elapsed_s); }
    catch (e) { toast(e.message); }
  }

  function initRun(r, savedAnswers, elapsed) {
    S.sessionId = r.session_id; S.mode = r.mode; S.level = r.level;
    S.questions = r.questions; S.answers = savedAnswers || {}; S.cur = 0;
    S.timeLimit = r.time_limit_s;
    // 실전 '이어서 풀기'는 서버가 잰 남은 시간부터 — 예전엔 마지막 자동 저장 시점부터 다시 셌다(감사).
    // 이미 시간이 끝났으면 문제를 다시 펼치지 않고, 시간 안에 저장된 답안으로 바로 채점한다.
    if (S.timeLimit && r.expired) {
      toast('시험 시간이 끝났습니다 — 저장된 답안으로 채점합니다.');
      submit();
      return;
    }
    show('run');
    renderAll();
    if (S.timeLimit) {
      const left = (r.remaining_s != null) ? r.remaining_s : (S.timeLimit - (elapsed || 0));
      startTimer(left);
    }
    $('btnPause').style.display = (S.mode === 'measure') ? 'inline-block' : 'none';
    S.autosaveId = setInterval(() => autosave(false), 20000);
  }

  function elapsedSec() { return S.timeLimit ? (S.timeLimit - (S.remaining||0)) : 0; }

  // 남은 시간은 마감 시각(벽시계)에서 계산한다 — 1초마다 1씩 빼면 백그라운드 탭에서 타이머가 느려져 시간이 늘었다.
  // 시간 제한의 기준은 서버(started_at)이고 이건 화면 표시·자동 제출용이다.
  function startTimer(sec) {
    S.deadline = Date.now() + Math.max(0, sec) * 1000;
    S.remaining = Math.max(0, sec);
    tickRender();
    S.timerId = setInterval(() => {
      S.remaining = Math.max(0, Math.round((S.deadline - Date.now()) / 1000));
      tickRender();
      if (S.remaining <= 0) { clearInterval(S.timerId); toast('시간 종료 — 자동 제출합니다.'); submit(); }
    }, 1000);
  }
  function tickRender() {
    if (S.remaining == null) { $('timer').textContent = ''; return; }
    const m = Math.floor(S.remaining/60), s = S.remaining%60;
    $('timer').textContent = '⏱ ' + m + ':' + String(s).padStart(2,'0');
  }

  // 실제 시험지처럼 전체 문항을 한 페이지에 나열
  function renderAll() {
    const list = $('qList'); list.innerHTML = '';
    S.questions.forEach((q, i) => {
      const card = document.createElement('div'); card.className = 'q-card'; card.id = 'q-' + i;
      const head = document.createElement('div');
      head.innerHTML = '<span class="q-no">' + (i+1) + '.</span>' +
                       '<span class="q-unit">' + escapeHtml(String(q.unit_id)) + '단원</span>';
      const txt = document.createElement('div'); txt.className = 'q-text'; txt.textContent = q.question;
      card.appendChild(head); card.appendChild(txt);
      if (q.type === 'subjective') {
        const ta = document.createElement('textarea');
        ta.style.cssText = 'width:100%; min-height:80px; padding:0.6rem; border-radius:8px; border:1px solid #d1d5db;';
        ta.value = S.answers[i] || '';
        ta.oninput = () => { S.answers[i] = ta.value; markAnswered(i); updateProgress(); };
        card.appendChild(ta);
      } else {
        (q.options || []).forEach(opt => {
          const d = document.createElement('div');
          d.className = 'opt' + (S.answers[i] === opt ? ' sel' : '');
          d.textContent = opt;
          d.onclick = () => {
            S.answers[i] = opt;
            card.querySelectorAll('.opt').forEach(x => x.classList.remove('sel'));
            d.classList.add('sel');
            markAnswered(i); updateProgress();
          };
          card.appendChild(d);
        });
      }
      if (isAnswered(i)) card.classList.add('answered');
      list.appendChild(card);
    });
    updateProgress();
  }
  function isAnswered(i) { return S.answers[i] != null && S.answers[i] !== ''; }
  function markAnswered(i) { const c = $('q-' + i); if (c) c.classList.toggle('answered', isAnswered(i)); }
  function answeredCount() { let n = 0; S.questions.forEach((q, i) => { if (isAnswered(i)) n++; }); return n; }
  function updateProgress() {
    const n = answeredCount(), tot = S.questions.length;
    $('runProgress').textContent = '응답 ' + n + ' / ' + tot;
    const hint = $('submitHint'); if (hint) hint.textContent = (n < tot) ? ('미응답 ' + (tot - n) + '문항') : '모든 문항 응답 완료';
  }

  async function autosave(pause) {
    if (!S.sessionId) return;
    try {
      await api('/api/diagnostic/answer', { method:'POST', body: JSON.stringify({
        session_id: S.sessionId, answers: S.answers, elapsed_s: elapsedSec(), pause: !!pause }) });
    } catch (e) { /* 무음 */ }
  }

  async function pause() {
    await autosave(true);
    clearInterval(S.timerId); clearInterval(S.autosaveId);
    toast('저장했습니다. 나중에 이어서 풀 수 있어요.');
    location.href = '/home';
  }

  async function submit() {
    clearInterval(S.timerId); clearInterval(S.autosaveId);
    $('btnSubmit').disabled = true;
    try {
      await autosave(false);
      const r = await api('/api/diagnostic/finish', { method:'POST', body: JSON.stringify({ session_id: S.sessionId }) });
      renderResult(r);
    } catch (e) { toast(e.message); $('btnSubmit').disabled = false; }
  }

  function renderResult(r) {
    show('result');
    const gradeTxt = r.est_grade ? (r.est_grade + '급') : '미달 (60점 미만)';
    $('gradeBox').innerHTML = '<div style="font-size:0.9rem; color:#64748b;">예상 급수</div>' +
      '<div style="font-size:3rem; font-weight:800; color:#667eea;">' + gradeTxt + '</div>' +
      '<div style="color:#64748b;">원점수 ' + r.raw_score + '점</div>' +
      (r.timed_out ? '<div style="color:#b45309; margin-top:0.4rem;">시험 시간이 지나 제출되어, 시간 안에 저장된 답안으로만 채점했습니다.</div>' : '');
    const ub = $('unitBars'); ub.innerHTML = '<h3>단원별 숙련도</h3>';
    (r.units || []).forEach(u => {
      const weak = (r.weak_units || []).includes(u.unit_id);
      ub.innerHTML += '<div style="margin:0.6rem 0;">' +
        '<div style="display:flex; justify-content:space-between; font-size:0.85rem;">' +
        '<span>' + u.unit_id + '단원 ' + escapeHtml(u.unit_name) + (weak ? ' ⚠️' : '') + '</span>' +
        '<span>' + u.mastery + ' (±구간 ' + u.ci_low + '~' + u.ci_high + ')</span></div>' +
        '<div class="bar"><span style="width:' + u.mastery + '%; ' + (weak?'background:#f59e0b;':'') + '"></span></div></div>';
    });
    if (r.est_grade) $('goalGrade').value = String(Math.max(1, r.est_grade - 1));
  }

  async function saveGoal() {
    $('btnGoal').disabled = true;
    try {
      await api('/api/goal', { method:'POST', body: JSON.stringify({
        target_grade: parseInt($('goalGrade').value, 10),
        exam_date: $('goalDate').value || null }) });
      toast('목표를 저장했습니다. 튜터로 이동합니다.');
      setTimeout(() => location.href = '/chat', 800);
    } catch (e) { toast(e.message); $('btnGoal').disabled = false; }
  }
});
</script>"""


@router.get("/diagnostic", response_class=HTMLResponse)
def diagnostic_page() -> str:
    return _layout("진단평가", _DIAG_BODY)
