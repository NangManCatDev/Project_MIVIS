# -*- coding: utf-8 -*-
"""BDI_edu 감사(2026-10-27) 남은 항목의 회귀 시험 — 임시 폴더의 데이터만 쓴다.

  #1  사용자는 토큰에서만 — 토큰이 없거나 만료면 401, body 의 user_id 는 무시.
  #2  users.storage_key — 기존 계정은 옛 경로 그대로(실제 students.db **사본**에 마이그레이션),
      새 계정은 소문자·충돌/‘tb_’ 회피, 로그인은 대소문자 무시, 경로 변환은 한 곳.
  #5  오답 에스컬레이션은 (사용자, 문제)마다 — 다른 문제를 풀어도 횟수가 안 줄고, 숙련도는 문제마다 처음 한 번.
  #6  진도는 이번 턴에 라우팅된 단원으로 — 현황·무관·PDF 턴은 기록 안 함, 종합 퀴즈는 문항별 단원.
  #10 교재를 다시 분할하면 옛 슬라이스·색인을 지우고, 색인은 슬라이스 서명이 다르면 다시 만든다.
  #12 전역 자원 쓰기는 관리자만(BDI_ADMIN_EMAILS, 없으면 루프백) — readonly 보호는 그대로.
  #13 실전 진단 시간은 서버 started_at 기준 — 이어 풀기는 실제 경과부터, 마감 뒤 답안은 거절.
  #14 퀴즈 턴의 대화 이력엔 문제만(정답·해설 없이) — 채점은 그대로 된다.

실데이터(BDI_edu/students.db·students/·pdfs/·textbook_book/·exam_keys/·logs/)에는 쓰지 않는다:
settings 의 경로와 모듈 상수를 모두 임시 폴더로 돌린 뒤 import 하고, 시작 전에 그것을 확인한다.
LLM 은 부르지 않는다(노드 실행기를 가짜로 바꾸고, 혹시 새는 호출은 닿지 않는 주소로 보낸다).
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:  # 한국어 Windows 콘솔(cp949)에서 '—' 같은 글자로 죽지 않게
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
BDI = ROOT / "BDI_edu"
REAL_DATA = [BDI / "students.db", BDI / "students", BDI / "pdfs", BDI / "textbook_book",
             BDI / "textbook_inbox", BDI / "exam_keys", BDI / "logs", BDI / "system_prompt"]

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)[:240]) if extra else ""))
    if not cond:
        ok = False


TMP = Path(tempfile.mkdtemp(prefix="bdi-edu-fix-test-"))
(TMP / "logs").mkdir()
(TMP / "students").mkdir()
(TMP / "system_prompt" / "_history").mkdir(parents=True)
(TMP / "system_prompt" / "dummy.txt").write_text("원본", encoding="utf-8")

# settings 를 만들기 전에 — 로그 폴더, LLM 주소(새는 호출은 닿지 않는 곳으로), 관리자 목록 비움
os.environ["BDI_LOG_DIR"] = str(TMP / "logs")
os.environ["OPENAI_API_KEY"] = "sk-test-dummy-not-a-key"
os.environ["OPENAI_BASE_URL"] = "http://127.0.0.1:9/v1"
os.environ["BDI_ADMIN_EMAILS"] = ""
os.environ["PROMPT_BDI"] = "1"
os.environ.pop("LEGACY_BDI", None)

sys.path.insert(0, str(BDI))
_cwd = os.getcwd()
os.chdir(TMP)  # 상대 경로로 읽는 NEO KB 등이 실데이터를 찾지 않게(읽기뿐이지만)

from config.settings import settings  # noqa: E402

settings.root_dir = TMP
settings.main_db_path = TMP / "students.db"
settings.students_db_dir = TMP / "students"
settings.log_dir = TMP / "logs"
settings.system_prompt_dir = TMP / "system_prompt"
settings.prompt_history_dir = TMP / "system_prompt" / "_history"
settings.admin_emails = frozenset()
settings.readonly_protect = True   # .env 값과 무관하게 기본(보호 ON)으로 시험

import interface.chat_ui as cui  # noqa: E402
from interface import accounts  # noqa: E402
from interface import pdf_routes as P  # noqa: E402
from interface import textbook_routes as TR  # noqa: E402
from interface import textbook_book_routes as TB  # noqa: E402
from interface import diagnostic_routes as DR  # noqa: E402
from prompt_bdi import belief_store  # noqa: E402
from prompt_bdi.orchestrator import PromptBDIOrchestrator  # noqa: E402
from prompt_bdi.state import BeliefState  # noqa: E402

# 전역 경로 상수도 임시 폴더로
(TMP / "textbook_book").mkdir()
(TMP / "textbook_inbox").mkdir()
(TMP / "exam_keys").mkdir()
TB.BOOK_DIR = TMP / "textbook_book"
TB.INBOX_DIR = TMP / "textbook_inbox"
TB.MANIFEST_PATH = TB.BOOK_DIR / "manifest.json"
TR.EXAM_KEYS_DIR = TMP / "exam_keys"
P._embed_texts = lambda texts: None   # 임베딩 대신 키워드 색인(네트워크 없음)

print("=== 실데이터 격리 확인 ===")
targets = {
    "main_db": Path(cui.DB_PATH), "students_dir": Path(cui.STUDENTS_DB_DIR), "pdf_root": P.PDF_ROOT,
    "book_dir": TB.BOOK_DIR, "manifest": TB.MANIFEST_PATH, "exam_keys": TR.EXAM_KEYS_DIR,
    "log_dir": settings.log_dir, "prompt_dir": settings.system_prompt_dir,
}
for name, pth in targets.items():
    inside = str(Path(pth).resolve()).startswith(str(TMP.resolve()))
    check(f"{name} 는 임시 폴더", inside, pth)
if not ok:
    print("실데이터를 가리키는 경로가 있어 중단합니다.")
    sys.exit(1)

from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(cui.app)                                   # client host = 'testclient' (루프백 아님)
local_client = TestClient(cui.app, client=("127.0.0.1", 50000))  # 이 컴퓨터에서 온 요청


# ── 가짜 노드 실행기(LLM 대신) ─────────────────────────────────────
class FakeNodes:
    def __init__(self):
        self.calls = []
        self.n = 0

    def _q(self, tag=""):
        self.n += 1
        return {"type": "objective", "question": f"질문{self.n}{tag} 다음 중 옳은 것은?",
                "options": ["① 가", "② 나", "③ 다", "④ 라", "⑤ 마"],
                "answer": "③ ANSWER-SECRET", "explanation": "EXPL-SECRET 해설"}

    def run(self, name, fallback=None, **v):
        self.calls.append((name, v))
        t = str(v.get("INPUT") or "")
        if name == "input_refine":
            return {"refine_text": "Unrelated input." if "날씨" in t else t}
        if name == "desire":
            if "현황" in t:
                return {"desire": "check_progress"}
            if "퀴즈" in t or "문제" in t:
                return {"desire": "take_quiz"}
            return {"desire": "study_unit"}
        if name == "intention":
            return {"intent": "correct"}
        if name == "unit_router":
            return {}
        if name == "diag_quiz":
            return {"questions": [self._q() for _ in range(int(v.get("COUNT") or 1))]}
        if name == "quiz":
            return self._q("단문")
        if name in ("qa", "qa_pdf"):
            return {"answer": "답변 본문"}
        if name == "output_refine":
            return {"refine_text": v.get("RAW_OUTPUT", "")}
        if name == "escalate":
            return {"message": f"STAGE{v.get('STAGE')}"}
        if name == "grade":
            return {"score": 0.0, "is_correct": False, "feedback": "x"}
        if name == "proactive_opener":
            return {"message": "안녕", "suggested_unit": 1}
        if name == "unit_focus":
            return {"message": "집중"}
        return dict(fallback or {})


fake = FakeNodes()
orch = PromptBDIOrchestrator(connector=object())
orch.nodes = fake
cui._prompt_orch = orch


def signup(email, pw="pass1234", c=client):
    r = c.post("/auth/signup", json={"email": email, "password": pw})
    return r


def auth(tok):
    return {"Authorization": "Bearer " + tok}


def sconn(email):
    c = sqlite3.connect(cui.get_student_db_path(email))
    c.row_factory = sqlite3.Row
    return c


# =====================================================================
print("\n=== #2 마이그레이션 — 실제 students.db 의 **사본**에서 ===")
real_db = BDI / "students.db"
if real_db.exists():
    copy_dir = TMP / "migr"
    copy_dir.mkdir()
    cp = copy_dir / "students.db"
    shutil.copy2(real_db, cp)          # 원본은 읽기만
    c = sqlite3.connect(cp)
    before_users = c.execute("SELECT id, email, hashed_password, created_at FROM users ORDER BY id").fetchall()
    before_tokens = c.execute("SELECT COUNT(*) FROM user_tokens").fetchone()[0]
    n1 = accounts.migrate_storage_keys(c)
    after = c.execute("SELECT id, email, storage_key FROM users ORDER BY id").fetchall()
    check("기존 행 전부 backfill", n1 == len(before_users) or all(r[2] for r in after), (n1, len(before_users)))
    check("키 = 옛 규칙 그대로(경로 불변)", all(r[2] == r[1].replace("@", "_").replace(".", "_") for r in after))
    n2 = accounts.migrate_storage_keys(c)
    check("두 번째 실행은 아무것도 안 바꾼다(멱등)", n2 == 0, n2)
    after2 = c.execute("SELECT id, email, hashed_password, created_at FROM users ORDER BY id").fetchall()
    check("기존 열·행은 그대로", after2 == before_users)
    check("다른 테이블(user_tokens) 그대로", c.execute("SELECT COUNT(*) FROM user_tokens").fetchone()[0] == before_tokens)
    idx = c.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='idx_users_storage_key'").fetchone()
    check("storage_key 유일 색인(대소문자 무시)", bool(idx))
    # 실제 학생 DB 파일이 이 키로 그대로 찾아지는가(목록만 본다 — 열지도 쓰지도 않는다). 데이터 상태에
    # 따라 달라지는 값이라 실패로 치지 않고 보여 주기만 한다.
    real_students = BDI / "students"
    if real_students.exists():
        keys = {r[2].lower() for r in after}
        files = [p.stem.lower() for p in real_students.glob("*.db")]
        found = [f for f in files if f in keys]
        print(f"  info 실제 학생 DB {len(files)}개 중 {len(found)}개가 계정 키로 그대로 찾아짐"
              + (f" (계정 없는 파일: {sorted(set(files) - keys)})" if len(found) != len(files) else ""))
    c.close()
else:
    print("  (실제 students.db 없음 — 사본 시험 건너뜀)")

print("\n=== #2 마이그레이션 — 옛 스키마의 임시 DB ===")
old = TMP / "old.db"
c = sqlite3.connect(old)
c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, "
          "full_name TEXT, hashed_password TEXT NOT NULL, created_at TEXT NOT NULL)")
c.execute("INSERT INTO users (email, hashed_password, created_at) VALUES ('Old.User@x.com','h','t')")
c.commit()
accounts.migrate_storage_keys(c)
check("대문자 섞인 옛 계정도 옛 키 그대로", c.execute("SELECT storage_key FROM users").fetchone()[0] == "Old_User_x_com")
c.close()

# =====================================================================
print("\n=== #2 새 계정의 저장소 키 ===")
# 이미 있는 계정(마이그레이션 전부터 있던 것처럼) — 옛 규칙의 키
c = sqlite3.connect(settings.main_db_path)
c.execute("INSERT INTO users (email, hashed_password, created_at, storage_key) VALUES (?,?,?,NULL)",
          ("legacy.user@x.com", cui.hash_password("pass1234"), "t"))
c.commit()
accounts.migrate_storage_keys(c)
c.close()
check("기존 계정 경로는 옛 규칙 그대로",
      Path(cui.get_student_db_path("legacy.user@x.com")) == settings.students_db_dir / "legacy_user_x_com.db")

r1 = signup("a.b@x.com")
r2 = signup("a_b@x.com")
check("가입 200", r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text))
p1, p2 = cui.get_student_db_path("a.b@x.com"), cui.get_student_db_path("a_b@x.com")
check("a.b@ 와 a_b@ 가 다른 DB 파일", p1 != p2, (p1, p2))
check("먼저 가입한 쪽은 옛 이름 그대로", Path(p1).name == "a_b_x_com.db", p1)
check("PDF 폴더도 다르다", P._user_dir("a.b@x.com") != P._user_dir("a_b@x.com"))

ra = signup("alice@x.com")
rt = signup("tb_u_alice@x.com")
check("tb_u_alice@ 가입", rt.status_code == 200, rt.text)
k_t = accounts.storage_key("tb_u_alice@x.com")
check("새 키는 'tb_' 로 시작하지 않는다", not k_t.lower().startswith("tb_"), k_t)
check("공격자 PDF 폴더 ≠ alice 의 개인 기출 폴더",
      P._user_dir("tb_u_alice@x.com") != P._user_dir(TR._tb_personal("alice@x.com")))
check("alice 개인 기출 폴더 이름은 옛 것 그대로", TR._tb_personal("alice@x.com") == "tb_u_alice_x_com")

rc = signup("Case@X.com")
check("가입 이메일은 소문자로 저장", rc.status_code == 200 and rc.json()["email"] == "case@x.com", rc.text)
rd = signup("case@x.com")
check("대소문자만 다른 재가입은 400", rd.status_code == 400, rd.text)
rl = client.post("/auth/login", json={"email": "CASE@x.com", "password": "pass1234"})
check("로그인은 대소문자 무시", rl.status_code == 200 and rl.json()["email"] == "case@x.com", rl.text)
rl2 = client.post("/auth/login", json={"email": "Legacy.User@x.com", "password": "pass1234"})
check("기존 계정도 대소문자 무시 로그인", rl2.status_code == 200 and rl2.json()["email"] == "legacy.user@x.com", rl2.text)

rs = signup("a/b@x.com")
ks = accounts.storage_key("a/b@x.com")
check("경로 구분자 같은 글자는 키에 남지 않는다", rs.status_code == 200 and "/" not in ks and "\\" not in ks, ks)
check("…그리고 a_b@·a.b@ 의 키와도 겹치지 않는다",
      ks.lower() not in {accounts.storage_key("a.b@x.com").lower(), accounts.storage_key("a_b@x.com").lower()}, ks)

(settings.students_db_dir / "orphan_x_com.db").write_bytes(b"")
signup("orphan@x.com")
check("디스크에 주인 없는 같은 이름 자료가 있으면 물려받지 않는다",
      accounts.storage_key("orphan@x.com") != "orphan_x_com", accounts.storage_key("orphan@x.com"))

# =====================================================================
print("\n=== #1 사용자는 토큰에서만 ===")
victim = "victim@x.com"
signup(victim)
tok = signup("stu@x.com").json()["access_token"]
STU = "stu@x.com"


def conv_count(email):
    c = sconn(email)
    try:
        return c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    finally:
        c.close()


v0 = conv_count(victim)
r = client.post("/ask", json={"text": "학습계획 짜줘", "user_id": victim})
check("토큰 없이 /ask → 401", r.status_code == 401, r.status_code)
check("…피해자 DB 에 아무것도 안 쓴다", conv_count(victim) == v0)
for path, body in [("/api/quiz/answer", {"question": "q", "user_answer": "1", "model_answer": "1", "user_id": victim}),
                   ("/grade/subjective", {"question": "q", "user_answer": "a", "model_answer": "b", "user_id": victim}),
                   ("/api/unit/focus", {"unit_id": 3}),
                   ("/api/unit/3/cards", None), ("/api/unit/3/mindmap", None)]:
    rr = client.post(path, json=body) if body is not None else client.post(path)
    check(f"토큰 없이 {path} → 401", rr.status_code == 401, rr.status_code)
for path in ["/api/units/overview", "/api/proactive/opener"]:
    rr = client.get(path)
    check(f"토큰 없이 {path} → 401", rr.status_code == 401, rr.status_code)

# 만료 토큰(25시간 전)
c = sqlite3.connect(settings.main_db_path)
c.execute("INSERT INTO user_tokens (token, email, created_at) VALUES (?,?,?)",
          ("expired-tok", victim, (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()))
c.commit()
c.close()
r = client.post("/ask", json={"text": "3단원 알려줘", "user_id": victim}, headers=auth("expired-tok"))
check("만료 토큰 /ask → 401(예전엔 body 이메일로 계속 쓰기)", r.status_code == 401, r.status_code)
check("401 본문은 한국어 안내", "로그인" in r.json().get("detail", ""), r.text)

s0 = conv_count(STU)
r = client.post("/ask", json={"text": "3단원 알려줘", "user_id": victim}, headers=auth(tok))
check("유효 토큰 /ask 200", r.status_code == 200 and r.json().get("success"), r.text[:200])
check("body 의 user_id 가 아니라 토큰 사용자에게 기록", conv_count(STU) == s0 + 1 and conv_count(victim) == v0)

src = (BDI / "interface" / "chat_ui.py").read_text(encoding="utf-8")
check("프런트가 401 을 로그인 화면으로 보낸다(handleAuthExpired)", "function handleAuthExpired" in src
      and src.count("isAuthExpired(") >= 8, src.count("isAuthExpired("))
check("프런트가 body 에 user_id 를 더 싣지 않는다", "user_id: currentUserEmail" not in src and "user_id:EMAIL" not in src)

# =====================================================================
print("\n=== #6 진도는 이번 턴에 라우팅된 단원으로 ===")


def unit_row(email, uid):
    c = sconn(email)
    try:
        r = c.execute("SELECT study_count, quiz_count, correct_count FROM unit_progress WHERE unit_id=?",
                      (str(uid),)).fetchone()
        return tuple(r) if r else (0, 0, 0)
    finally:
        c.close()


def last_conv(email):
    c = sconn(email)
    try:
        return dict(c.execute("SELECT question, answer, intention, topic FROM conversations "
                              "ORDER BY id DESC LIMIT 1").fetchone())
    finally:
        c.close()


u3 = unit_row(STU, 3)
check("3단원 공부 턴은 3단원 기록", u3[0] >= 1 and last_conv(STU)["topic"] == "3", (u3, last_conv(STU)))
for text, label in [("내 학습 현황 알려줘", "현황"), ("오늘 날씨 어때", "무관")]:
    cui.run_bdi_pipeline(text, STU)
    check(f"{label} 턴은 직전 단원(3)에 기록 안 함", unit_row(STU, 3) == u3, unit_row(STU, 3))
    check(f"{label} 턴의 이력 topic 은 비어 있다", last_conv(STU)["topic"] is None, last_conv(STU))

_orig_multi = P.build_multi_pdf_context
P.build_multi_pdf_context = lambda email, ids, q: ("[참고 PDF]\n본문", [{"title": "내 PDF", "page": 1, "score": 1.0}])
try:
    res = cui.run_bdi_pipeline("이 PDF 의 요점은?", STU, selected_pdf_ids=["abcdef12"])
finally:
    P.build_multi_pdf_context = _orig_multi
check("PDF 근거 턴 답변", "답변" in res.get("final_answer", ""), res.get("final_answer"))
check("PDF 턴은 직전 단원(3)에 기록 안 함", unit_row(STU, 3) == u3, unit_row(STU, 3))

u4 = unit_row(STU, 4)
res = cui.run_bdi_pipeline("4단원 퀴즈 내줘", STU)
ql = res.get("quiz_list") or []
check("단원 퀴즈 3문제, 모두 4단원", len(ql) == 3 and all(q.get("unit_id") == "4" for q in ql), [q.get("unit_id") for q in ql])
check("퀴즈 요청은 4단원 학습으로 1(퀴즈 수는 채점 때만)", unit_row(STU, 4) == (u4[0] + 1, u4[1], u4[2]), unit_row(STU, 4))

# 종합 퀴즈: 취약 단원 2·5
c = sconn(STU)
b = belief_store.load_belief(c) or BeliefState()
b.unit_mastery = {1: 90.0, 2: 30.0, 3: 80.0, 5: 40.0}
cur_before = b.current_unit
belief_store.save_belief(c, b)
c.close()
cui._prompt_beliefs.pop(STU, None)
before2, before5 = unit_row(STU, 2), unit_row(STU, 5)
res = cui.run_bdi_pipeline("종합퀴즈 내줘", STU)
ql = res.get("quiz_list") or []
ids = [q.get("unit_id") for q in ql]
check("종합 퀴즈: 문항마다 출제 단원(2·2·5)", ids == ["2", "2", "5"], ids)
check("종합 퀴즈는 targets[0] 단원을 일괄로 붙이지 않는다", (res.get("bdi_assessment") or {}).get("detected_unit") is None)
check("종합 퀴즈 생성은 진도를 안 올린다", unit_row(STU, 2) == before2 and unit_row(STU, 5) == before5)
c = sconn(STU)
b2 = belief_store.load_belief(c)
c.close()
check("종합 퀴즈가 current_unit 을 첫 단원으로 바꾸지 않는다", b2.current_unit == cur_before, (b2.current_unit, cur_before))

# =====================================================================
print("\n=== #14 퀴즈 이력엔 문제만 ===")
cui.run_bdi_pipeline("4단원 퀴즈 내줘", STU)
lc = last_conv(STU)
check("이력에 문제는 남는다", "질문" in lc["answer"] and "① 가" in lc["answer"], lc["answer"][:120])
check("이력에 정답·해설이 없다", "ANSWER-SECRET" not in lc["answer"] and "EXPL-SECRET" not in lc["answer"]
      and "정답" not in lc["answer"], lc["answer"][:200])
h = client.get("/history", headers=auth(tok)).json()["messages"]
check("/history 로 새로 고쳐도 정답이 안 보인다", all("ANSWER-SECRET" not in (m.get("answer") or "") for m in h))
check("응답의 문항 데이터에는 정답이 있다(화면 채점용)",
      all("ANSWER-SECRET" in (q.get("answer") or "") for q in (cui.run_bdi_pipeline("4단원 퀴즈 내줘", STU).get("quiz_list") or [])))
legacy = "문제: 임진왜란은?\n① 가\n② 나\n정답: ② 나 - 설명\n해설: 비밀"
check("레거시 문자열에서도 정답 줄부터 자른다", cui._strip_quiz_answers(legacy) == "문제: 임진왜란은?\n① 가\n② 나",
      cui._strip_quiz_answers(legacy))

# =====================================================================
print("\n=== #5 오답 에스컬레이션은 (사용자, 문제)마다 ===")


def ans(q, a, model="3", unit="2"):
    return client.post("/api/quiz/answer", headers=auth(tok),
                       json={"question": q, "user_answer": a, "model_answer": model, "q_type": "objective",
                             "unit_id": unit}).json()


def quiz_rows(q):
    c = sconn(STU)
    try:
        return c.execute("SELECT is_correct FROM quiz_history WHERE question=?", (q,)).fetchall()
    finally:
        c.close()


u2 = unit_row(STU, 2)
Q1, Q2, Q3, Q4 = "에스컬 문제 하나?", "에스컬 문제 둘?", "에스컬 문제 셋?", "에스컬 문제 넷?"
d = ans(Q1, "1")
check("Q1 오답 1차 = 힌트", d.get("stage") == "hint" and d.get("attempt") == 1, d)
d = ans(Q2, "1")
check("Q2 오답 1차 = 힌트", d.get("stage") == "hint" and d.get("attempt") == 1, d)
d = ans(Q1, "2")
check("Q2 를 풀고 와도 Q1 은 2차(유도질문)", d.get("stage") == "leading" and d.get("attempt") == 2, d)
d = ans(Q1, "4")
check("Q1 3차 = 설명 + 정답 공개", d.get("stage") == "explain" and d.get("reveal") is True, d)
check("Q1 은 처음 채점(오답)으로 한 번만 기록", [r[0] for r in quiz_rows(Q1)] == [0], quiz_rows(Q1))
check("Q2 는 포기해도(1차 오답 뒤) 기록된다", [r[0] for r in quiz_rows(Q2)] == [0], quiz_rows(Q2))
d = ans(Q3, "3")
d2 = ans(Q3, "3")
check("Q3 정답", d.get("correct") is True and d2.get("correct") is True)
check("Q3 는 한 번만(다시 눌러도 두 번 안 센다)", [r[0] for r in quiz_rows(Q3)] == [1], quiz_rows(Q3))
ans(Q4, "1")
d = ans(Q4, "3")
check("Q4 오답 뒤 정답", d.get("correct") is True, d)
check("Q4 는 처음 채점(오답)으로 기록", [r[0] for r in quiz_rows(Q4)] == [0], quiz_rows(Q4))
u2b = unit_row(STU, 2)
check("unit_progress 퀴즈 수 = 문제 수(4), 정답 1", (u2b[1] - u2[1], u2b[2] - u2[2]) == (4, 1), (u2, u2b))
check("/grade/subjective 와 같은 장부 — 이미 센 문제는 다시 안 센다", cui._claim_first_attempt(STU, Q1) is False)
check("공백만 다른 같은 문제도 같은 키", cui._quiz_qkey("a  b\n") == cui._quiz_qkey("a b"))

Q5 = "포커스 문제?"
ans(Q5, "1")
client.post("/api/unit/focus", headers=auth(tok), json={"unit_id": 2})
d = ans(Q5, "1")
check("단원 포커스 전환은 에스컬레이션을 처음으로(거부권)", d.get("stage") == "hint", d)
check("…그래도 숙련도는 한 번만", len(quiz_rows(Q5)) == 1, quiz_rows(Q5))

old_max = cui._QUIZ_ATTEMPTS_MAX
cui._QUIZ_ATTEMPTS_MAX = 5
for i in range(20):
    cui._claim_first_attempt("x@x.com", f"bound {i}")
check("슬롯 수에 한도가 있다", len(cui._quiz_attempts) <= 5, len(cui._quiz_attempts))
cui._QUIZ_ATTEMPTS_MAX = old_max

# =====================================================================
print("\n=== #12 관리자 판정 ===")
check("설정 없음: 127.0.0.1 은 관리자", accounts.is_admin("u@x.com", "127.0.0.1"))
check("설정 없음: ::1 은 관리자", accounts.is_admin("u@x.com", "::1"))
check("설정 없음: ::ffff:127.0.0.1 도 루프백", accounts.is_admin("u@x.com", "::ffff:127.0.0.1"))
check("설정 없음: 원격·이름은 아니다", not accounts.is_admin("u@x.com", "192.168.0.5")
      and not accounts.is_admin("u@x.com", "testclient") and not accounts.is_admin("u@x.com", ""))
settings.admin_emails = frozenset({"boss@x.com"})
check("설정 있음: 목록 계정은 어디서든(대소문자 무시)", accounts.is_admin("Boss@X.com", "8.8.8.8"))
check("설정 있음: 다른 계정은 루프백이어도 아니다", not accounts.is_admin("u@x.com", "127.0.0.1"))
settings.admin_emails = frozenset()

key_body = {"title": "t", "answers": {"1": {"a": 3}}}
r = client.post("/api/textbook/exam-keys/k1", json=key_body, headers=auth(tok))
check("원격 일반 사용자: 정답표 저장 403", r.status_code == 403 and "관리자" in r.json().get("detail", ""), r.text)
check("…파일도 안 생긴다", not (TR.EXAM_KEYS_DIR / "k1.json").exists())
r = local_client.post("/api/textbook/exam-keys/k1", json=key_body, headers=auth(tok))
check("이 컴퓨터(127.0.0.1)에서는 설정 없이도 관리자 → 200", r.status_code == 200, r.text)
r = client.put("/api/prompts/dummy.txt", json={"content": "변조"}, headers=auth(tok))
check("원격: 시스템 프롬프트 저장 403", r.status_code == 403, r.text)
r = local_client.put("/api/prompts/dummy.txt", json={"content": "변조"}, headers=auth(tok))
check("관리자여도 readonly 보호는 그대로(403 읽기 전용)", r.status_code == 403 and "읽기 전용" in r.json().get("detail", ""), r.text)
check("…프롬프트 파일 그대로", (settings.system_prompt_dir / "dummy.txt").read_text(encoding="utf-8") == "원본")
r = client.post("/api/prompts/dummy.txt/restore?version=dummy.txt.x.txt", headers=auth(tok))
check("원격: 프롬프트 복원 403", r.status_code == 403, r.status_code)
r = client.post("/api/db/query", json={"sql": "SELECT 1"}, headers=auth(tok))
check("원격: SQL 실행 403", r.status_code == 403, r.status_code)
r = client.post("/api/textbook-book/map", json={"tutor_unit": 1, "book_unit": 1}, headers=auth(tok))
check("원격: 교재 연결 403", r.status_code == 403, r.status_code)
r = client.post("/api/textbook-book/split", json={"source": "x.pdf", "units": []}, headers=auth(tok))
check("원격: 교재 분할 403", r.status_code == 403, r.status_code)
r = client.post("/api/textbook/exam-keys/parse", files={"file": ("k.pdf", b"%PDF-1.4", "application/pdf")},
                headers=auth(tok))
check("원격: 정답표 파싱 403", r.status_code == 403, r.status_code)
r = client.post("/api/textbook/upload", files={"file": ("s.pdf", b"%PDF-1.4", "application/pdf")},
                data={"scope": "shared"}, headers=auth(tok))
check("원격: 공용 교재 올리기 403", r.status_code == 403, r.status_code)

# 공용/개인 세트의 정답표 연결
shared_id, own_id = "aaaaaaaa1111", "bbbbbbbb2222"
for ns, pid in [(TR.TB_SHARED, shared_id), (TR._tb_personal(STU), own_id)]:
    pp = P._pdf_paths(ns, pid)
    pp["pdf"].write_bytes(b"%PDF-1.4")
    P._save_meta(pp["meta"], {"pdf_id": pid, "owner": "someone@x.com"})
r = client.post(f"/api/textbook/{shared_id}/exam-code", json={"exam_code": "k1"}, headers=auth(tok))
check("원격 일반 사용자: 공용 세트 정답표 연결 403", r.status_code == 403, r.status_code)
check("…공용 meta 그대로", "exam_code" not in P._load_meta(P._pdf_paths(TR.TB_SHARED, shared_id)["meta"]))
r = client.post(f"/api/textbook/{own_id}/exam-code", json={"exam_code": "k1"}, headers=auth(tok))
check("자기 개인 세트 연결은 누구나 200", r.status_code == 200, r.text)
settings.admin_emails = frozenset({"stu@x.com"})
r = client.post(f"/api/textbook/{shared_id}/exam-code", json={"exam_code": "k1"}, headers=auth(tok))
check("BDI_ADMIN_EMAILS 계정은 원격에서도 공용 연결 200", r.status_code == 200, r.text)
settings.admin_emails = frozenset()

# =====================================================================
print("\n=== #10 교재 재분할 — 옛 슬라이스·색인 정리 ===")
import fitz  # noqa: E402

src_pdf = TB.INBOX_DIR / "book.pdf"
doc = fitz.open()
for i in range(1, 9):
    pg = doc.new_page()
    pg.insert_text((50, 60), (f"Page {i} Goryeo history text for slicing test. " * 6)[:300], fontsize=9)
doc.save(str(src_pdf))
doc.close()

units = [{"n": 1, "start": 1, "end": 2}, {"n": 2, "start": 3, "end": 4},
         {"n": 3, "start": 5, "end": 6}, {"n": 4, "start": 7, "end": 8}]
r = local_client.post("/api/textbook-book/split", json={"source": "book.pdf", "units": units}, headers=auth(tok))
check("관리자(루프백) 분할 200", r.status_code == 200, r.text[:200])
check("슬라이스 4개", sorted(p.name for p in TB.BOOK_DIR.glob("unit_*.pdf")) ==
      ["unit_1.pdf", "unit_2.pdf", "unit_3.pdf", "unit_4.pdf"])
check("색인 빌드(서명 포함)", TB.ensure_slice_indexed(1) and TB.ensure_slice_indexed(4))
st1 = P._load_vector_store(TB._TB_BOOK_NS, "unit_1")
check("색인에 source_sig 가 있다", bool(st1 and st1.get("source_sig")), (st1 or {}).keys())
TB._save_manifest(dict(TB._load_manifest(), map={"5": 4, "1": 1}))

units2 = [{"n": 1, "start": 1, "end": 4}, {"n": 2, "start": 5, "end": 8}]
r = local_client.post("/api/textbook-book/split", json={"source": "book.pdf", "units": units2}, headers=auth(tok))
check("다시 분할 200", r.status_code == 200, r.text[:200])
check("새 manifest 에 없는 슬라이스(unit_3·4) 삭제",
      sorted(p.name for p in TB.BOOK_DIR.glob("unit_*.pdf")) == ["unit_1.pdf", "unit_2.pdf"])
check("옛 색인(unit_*.vec.json) 전부 삭제", not list(P._user_dir(TB._TB_BOOK_NS).glob("unit_*.vec.json")))
check("사라진 교재 단원을 가리키던 연결은 빠진다", TB._load_manifest().get("map") == {"1": 1}, TB._load_manifest().get("map"))
check("unit_4 는 이제 색인되지 않는다(옛 색인 재사용 없음)", TB.ensure_slice_indexed(4) is False)

# 분할 밖에서 슬라이스가 바뀐 경우(서명 불일치) — 다시 만든다
check("unit_1 새로 색인", TB.ensure_slice_indexed(1))
sig_before = P._load_vector_store(TB._TB_BOOK_NS, "unit_1")["source_sig"]
time.sleep(0.05)
d1 = fitz.open()
for i in range(3):
    d1.new_page().insert_text((50, 60), ("Replaced slice page %d text " % i) * 8, fontsize=9)
d1.save(str(TB.BOOK_DIR / "unit_1.pdf"))
d1.close()
check("슬라이스가 바뀌면 다시 빌드", TB.ensure_slice_indexed(1)
      and P._load_vector_store(TB._TB_BOOK_NS, "unit_1")["source_sig"] != sig_before)
# 서명 없는 옛 색인이 슬라이스보다 오래됐으면 다시 만든다
vp = P._vec_path(TB._TB_BOOK_NS, "unit_2")
vp.write_text(json.dumps({"pdf_id": "unit_2", "has_embeddings": False, "chunks": [{"text": "STALE", "page": 99}],
                          "vectors": []}), encoding="utf-8")
past = time.time() - 3600
os.utime(vp, (past, past))
check("서명 없는 옛 색인(슬라이스보다 오래됨)은 다시 빌드", TB.ensure_slice_indexed(2)
      and "STALE" not in json.dumps(P._load_vector_store(TB._TB_BOOK_NS, "unit_2")))

# =====================================================================
print("\n=== #13 실전 진단 시간은 서버 시계로 ===")
now = datetime.now(timezone.utc)
t = DR._real_timing((now - timedelta(seconds=100)).isoformat(), 4800, now=now)
check("경과·남은 시간 계산", t["elapsed_s"] == 100 and t["remaining_s"] == 4700 and not t["expired"], t)
t = DR._real_timing((now - timedelta(seconds=4810)).isoformat(), 4800, now=now)
check("마감 직후(여유 안)는 expired 이나 late 아님", t["expired"] and not t["late"] and t["elapsed_s"] == 4800, t)
t = DR._real_timing((now - timedelta(hours=3)).isoformat(), 4800, now=now)
check("한참 뒤는 late", t["late"] and t["remaining_s"] == 0, t)
check("수준측정(제한 없음)은 None", DR._real_timing(now.isoformat(), None) is None)

qs = [{"idx": 0, "unit_id": 1, "type": "objective", "question": "a", "options": ["① x", "② y"], "answer": "① x"},
      {"idx": 1, "unit_id": 2, "type": "objective", "question": "b", "options": ["① x", "② y"], "answer": "② y"}]


def make_session(started, mode="real", limit=4800, answers=None):
    c = sconn(STU)
    try:
        cur = c.execute("INSERT INTO diagnostic_sessions (mode, level, status, questions, answers, time_limit_s, "
                        "started_at, elapsed_s, last_updated) VALUES (?,?,?,?,?,?,?,?,?)",
                        (mode, "simhwa", "in_progress", json.dumps(qs, ensure_ascii=False),
                         json.dumps(answers or {}), limit, started.isoformat(), 0, started.isoformat()))
        c.commit()
        return cur.lastrowid
    finally:
        c.close()


sid = make_session(now - timedelta(seconds=60))
r = client.post("/api/diagnostic/answer", headers=auth(tok), json={"session_id": sid, "answers": {"0": "① x"}, "elapsed_s": 5})
check("시간 안 답안은 받는다", r.status_code == 200, r.text)
c = sconn(STU)
el = c.execute("SELECT elapsed_s FROM diagnostic_sessions WHERE id=?", (sid,)).fetchone()[0]
c.close()
check("경과는 클라이언트 값(5)이 아니라 서버 시계(~60)", 55 <= el <= 120, el)
rs = client.get(f"/api/diagnostic/resume?session_id={sid}", headers=auth(tok)).json()
check("이어 풀기는 실제 남은 시간부터", 4680 <= rs["remaining_s"] <= 4745 and rs["expired"] is False, rs.get("remaining_s"))

sid2 = make_session(now - timedelta(hours=2), answers={"0": "① x"})
r = client.post("/api/diagnostic/answer", headers=auth(tok), json={"session_id": sid2, "answers": {"1": "② y"}, "elapsed_s": 10})
check("마감 뒤 답안은 409", r.status_code == 409 and "시간" in r.json().get("detail", ""), r.text)
rs = client.get(f"/api/diagnostic/resume?session_id={sid2}", headers=auth(tok)).json()
check("탭을 닫고 2시간 뒤 이어 풀기 → expired, 남은 0", rs["expired"] is True and rs["remaining_s"] == 0, rs)
st = client.get("/api/diagnostic/status", headers=auth(tok)).json()
check("status 의 진행 세션에도 서버 기준 시간", (st.get("active_session") or {}).get("remaining_s") is not None, st)
fin = client.post("/api/diagnostic/finish", headers=auth(tok), json={"session_id": sid2}).json()
check("늦은 제출은 timed_out 표시", fin.get("timed_out") is True, fin)
check("…채점은 시간 안에 저장된 답안만(1/2)", fin.get("raw_score") == 50.0, fin.get("raw_score"))
check("…경과는 제한에서 멈춘다", fin.get("elapsed_s") == 4800, fin.get("elapsed_s"))

sid3 = make_session(now - timedelta(hours=5), mode="measure", limit=None)
r = client.post("/api/diagnostic/answer", headers=auth(tok), json={"session_id": sid3, "answers": {"0": "① x"}, "elapsed_s": 42})
c = sconn(STU)
el3 = c.execute("SELECT elapsed_s FROM diagnostic_sessions WHERE id=?", (sid3,)).fetchone()[0]
c.close()
check("수준측정은 시간 제한이 없어 그대로 받는다", r.status_code == 200 and el3 == 42, (r.status_code, el3))

# =====================================================================
print("\n=== 화면이 그대로 그려진다 ===")
for path, marker in [("/chat", "function handleAuthExpired"), ("/unit/3", "function uExpired"),
                     ("/diagnostic", "S.deadline"), ("/textbook-split", "ts-split"),
                     ("/admin/prompts", "fileList")]:
    rr = client.get(path)
    check(f"GET {path} 200", rr.status_code == 200 and marker in rr.text, rr.status_code)

# =====================================================================
os.chdir(_cwd)
import logging  # noqa: E402

logging.shutdown()   # 임시 폴더의 bdi.log 를 놓아야 지워진다(Windows)
shutil.rmtree(TMP, ignore_errors=True)
print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
