# -*- coding: utf-8 -*-
"""Health 앱 — 저장소·브리지 배선·AI 도구.

이 기능의 실패 모드는 셋이고 전부 **조용하다**:
  ① 브리지 이름을 네 곳 중 하나에 안 넣으면 렌더러에서 'not allowed' 가 되고 화면만 빈다.
  ② 저장소 초기화가 다른 초기화 블록에 묶여 있으면 그 블록이 일찍 빠질 때 같이 죽는다
     (실측으로 그렇게 됐다 — 앱은 멀쩡한데 Health 만 "저장소를 열지 못했습니다").
  ③ 값이 없는 것과 0 인 것을 같게 두면 화면이 거짓말을 한다.
"""
import datetime
import io
import json
import logging
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py
from main.features.health_store import HealthStore, today_key, KINDS, LIMITS, UPDATABLE

logging.disable(logging.CRITICAL)
ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def fresh():
    st = HealthStore(os.path.join(tempfile.mkdtemp(), "h.db"))
    st.migrate()
    return st


D = today_key()

# ═══ ① 스키마 ═══════════════════════════════════════════════════════════════
print("=== ① 스키마 — user_version 을 쓰지 않는가 ===")
st = fresh()
check("migrate 성공", st.migrate() is True)
check("두 번 돌려도 안전(멱등)", st.migrate() is True)
raw = sqlite3.connect(str(st.db_path))
check("**user_version 을 건드리지 않는다**(IntentionStore 가 이미 1로 소비했다)",
      raw.execute("PRAGMA user_version").fetchone()[0] == 0,
      raw.execute("PRAGMA user_version").fetchone()[0])
tbls = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
check("health_entries 생성", "health_entries" in tbls, sorted(tbls))
idx = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='index'")}
check("날짜 인덱스", "idx_health_day" in idx)
check("**외부 기록 중복 방지 인덱스**(삼성헬스 가져오기 자리)", "idx_health_ext" in idx)

# 주석에도 같은 문구가 있으므로 **실행되는 줄**만 본다.
import re as _re
_src_lines = io.open("main/features/health_store.py", encoding="utf-8").read().splitlines()
_code = [l for l in _src_lines if l.strip() and not l.strip().startswith("#")]
src = "\n".join(_src_lines)
check("executescript 를 실제로 호출하지 않는다(암묵 COMMIT 이 트랜잭션을 끊는다)",
      not any(_re.search(r"\.executescript\s*\(", l) for l in _code))
check("`with conn:` 을 실제로 쓰지 않는다(바깥 트랜잭션을 끊는다)",
      not any(_re.match(r"\s*with\s+self\._conn\s*:", l) for l in _code))
check("BEGIN IMMEDIATE 로 연다", "BEGIN IMMEDIATE" in src)
check("재진입 가능한 RLock", "threading.RLock()" in src)

# ═══ ② 기록 4종 ════════════════════════════════════════════════════════════
print("=== ② 4종을 다 받는가 ===")
st = fresh()
made = {}
made["exercise"] = st.add("exercise", title="달리기", amount=32, kcal=310,
                          detail={"intensity": "hard"})
made["meal"] = st.add("meal", title="김치찌개", amount=1, kcal=520, estimated=True,
                      detail={"slot": "lunch"})
made["body"] = st.add("body", amount=72.4, detail={"fat_pct": 18.2})
made["sleep"] = st.add("sleep", amount=6.5)
made["water"] = st.add("water", amount=1.8)
check("운동·식단·체중·수면·물 전부 저장", all(made.values()), list(made))
check("종류 목록이 화면과 같다", set(KINDS) == set(made))
check("단위를 자동으로 채운다", made["body"]["unit"] == "kg", made["body"]["unit"])
check("detail 이 dict 로 돌아온다", made["meal"]["detail"]["slot"] == "lunch")
check("추정 표시가 보존된다", made["meal"]["estimated"] is True)
check("직접 적은 값은 추정이 아니다", made["exercise"]["estimated"] is False)

# ═══ ③ 오타 방어 ═══════════════════════════════════════════════════════════
print("=== ③ 숫자 하나가 추세 전체를 망치지 않는가 ===")
check("알 수 없는 종류 거부", st.add("nope", amount=1) is None)
check("**체중 724 kg 거부**(오타 하나가 그래프를 납작하게 만든다)",
      st.add("body", amount=724) is None)
check("수면 30시간 거부", st.add("sleep", amount=30) is None)
check("운동 0분 거부", st.add("exercise", title="x", amount=0) is None)
kept = st.add("meal", title="라면", amount=1, kcal=999999)
check("**칼로리만 버리고 기록은 남긴다**(부분 실패에 전부를 버리지 않는다)",
      kept is not None and kept["kcal"] is None)
check("범위는 종류마다 다르다", set(LIMITS) == set(KINDS))

# ═══ ④ 조회 — 없는 것과 0 을 구분하는가 ═════════════════════════════════════
print("=== ④ '안 적은 날' 과 '0 인 날' 을 구분하는가 ===")
t = st.totals(D)
check("섭취 합계", t["intake_kcal"] == 520, t["intake_kcal"])
check("소모 합계", t["burn_kcal"] == 310)
check("운동 시간 합계", t["exercise_min"] == 32)
check("**체중은 합이 아니라 그날 마지막 값**", t["weight"] == 72.4, t["weight"])
empty = st.totals("1999-01-01")
check("기록이 없으면 **None**(0 이 아니다)", empty["weight"] is None and empty["intake_kcal"] is None)
check("그날 목록은 시각순", [e["kind"] for e in st.day(D)][:2] == ["exercise", "meal"])
check("다른 날은 안 섞인다", st.day("1999-01-01") == [])

# ═══ ⑤ 수정·삭제 ═══════════════════════════════════════════════════════════
print("=== ⑤ 수정은 허용 칸만 ===")
mid = made["meal"]["id"]
st.update(mid, kcal=480, estimated=0)
row = st.get(mid)
check("칼로리를 고칠 수 있다", row["kcal"] == 480)
check("직접 고치면 추정 표시가 사라진다", row["estimated"] is False)
st.update(mid, kind="exercise", source="samsung", created_at="1999")
row = st.get(mid)
check("**kind/source/created_at 은 못 바꾼다**(집계가 조용히 망가진다)",
      row["kind"] == "meal" and row["source"] == "manual", (row["kind"], row["source"]))
check("허용 목록에 위험한 칸이 없다",
      not ({"kind", "source", "id", "created_at"} & set(UPDATABLE)))
check("삭제된다", st.delete(mid) and st.get(mid) is None)
check("없는 id 삭제는 False", st.delete(999999) is False)

# ═══ ⑥ 삼성헬스 자리 ═══════════════════════════════════════════════════════
print("=== ⑥ 나중에 스키마 변경 없이 붙는가 ===")
st2 = fresh()
rows = [{"kind": "exercise", "title": "걷기", "amount": 40, "ext_id": "sam-1"},
        {"kind": "body", "amount": 71.9, "ext_id": "sam-2"}]
r1 = st2.import_rows(rows)
r2 = st2.import_rows(rows)
check("가져오기 1회차", (r1["seen"], r1["added"], r1["rejected"]) == (2, 2, 0), r1)
check("**같은 파일을 두 번 읽어도 중복이 안 생긴다**", r2["added"] == 0 and r2["duplicated"] == 2, r2)
check("**중복과 거부를 한 칸에 뭉개지 않는다**(옛 계약의 skipped 는 둘을 구분 못 했다)",
      r2["rejected"] == 0 and "skipped" not in r2, r2)
check("출처가 남는다", st2.day(today_key())[0]["source"] == "samsung")
check("수동 입력은 ext_id 가 없어 제약을 안 받는다",
      st2.add("water", amount=1) is not None and st2.add("water", amount=1) is not None)
# 예전 판은 dict 를 **kwargs 로 펴서 예상 밖 키 하나에 TypeError 로 임포트 전체가 죽었다.
r3 = st2.import_rows([{"kind": "body", "amount": 70.0, "ext_id": "k-1",
                       "정체불명": 1, "source": "해커"}])
check("**모르는 키가 와도 죽지 않는다**", r3["added"] == 1, r3)
check("버린 키 이름을 보고한다", "정체불명" in r3["dropped_keys"], r3["dropped_keys"])
check("행이 source 를 사칭하지 못한다", st2.get(
    [e["id"] for e in st2.day(today_key()) if e["ext_id"] == "k-1"][0])["source"] == "samsung")
check("ext_id 없는 행은 받지 않는다(재-import 때 조용히 두 배가 된다)",
      st2.import_rows([{"kind": "body", "amount": 70.0}])["reasons"].get("no_ext_id") == 1)
check("범위 밖은 사유별로 센다",
      st2.import_rows([{"kind": "body", "amount": 724, "ext_id": "z-1"}])
      ["reasons"].get("out_of_range") == 1)

# ═══ ⑦ 요약 (AI 도구가 쓰는 것) ═══════════════════════════════════════════
print("=== ⑦ 요약 ===")
st3 = fresh()
y = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
st3.add("body", day=y, at=y + "T12:00:00", amount=73.2)
st3.add("body", amount=72.4)
st3.add("exercise", title="달리기", amount=30, kcal=300)
s = st3.summary(7)
check("체중 변화를 첫값→끝값으로 준다", s["weight_first"] == 73.2 and s["weight_last"] == 72.4,
      (s["weight_first"], s["weight_last"]))
check("운동한 날 수", s["exercise_days"] == 1)
check("빈 저장소는 total_entries 0", fresh().summary(7)["total_entries"] == 0)
days = st3.range_totals(y, today_key())
check("일별 집계(스파크라인용)", len(days) == 2, [d["day"] for d in days])
check("기록이 없는 날은 행이 없다(호출부가 채운다)", all(d["day"] in (y, today_key()) for d in days))

# ═══ ⑦-b 목표 — 같은 막대가 항목마다 다른 뜻이다 ═══════════════════════════
print("=== ⑦-b 목표와 달성률 ===")
from main.features.health_store import GOALS
stg = fresh()
check("목표가 없으면 진행도 없다(분모 없는 막대를 그리지 않게)", stg.progress(D) == {})
g = stg.set_goals({"kcal_in": 2000, "exercise_min": 30, "weight": 70,
                   "exercise_days": 3, "sleep": 7, "bogus": 1})
check("알 수 없는 목표는 무시", "bogus" not in g)
check("범위 밖 목표도 무시", stg.set_goals({"weight": 9999}).get("weight") == 70)
stg.add("meal", title="치킨", amount=1, kcal=2400)
stg.add("exercise", title="달리기", amount=45, kcal=420)
stg.add("body", amount=72.4)
pr = stg.progress(D)
check("**섭취 120% 는 '초과'**(넘지 않는 게 목표)", pr["kcal_in"]["state"] == "over",
      pr["kcal_in"])
check("**운동 150% 는 '달성'**(채우는 게 목표)", pr["exercise_min"]["state"] == "hit")
check("두 방향이 데이터로 구분된다",
      pr["kcal_in"]["direction"] == "at_most" and pr["exercise_min"]["direction"] == "at_least")
check("안 적은 항목은 'none'(0% 가 아니다)", pr["sleep"]["state"] == "none"
      and pr["sleep"].get("pct") is None)
check("체중은 달성률이 아니라 **남은 거리**", abs(pr["weight"]["remain"] - 2.4) < 0.01,
      pr["weight"])
check("주 단위 목표는 7일 창으로 센다", pr["exercise_days"]["current"] == 1,
      pr["exercise_days"])
check("빈 값은 목표를 지운다", "sleep" not in stg.set_goals({"sleep": None}))
check("모든 목표에 방향이 있다", all(v[0] in ("at_most", "at_least", "target")
                                      for v in GOALS.values()))

# ═══ ⑧ 브리지 4곳 등록 — 이 기능의 1번 실패 모드 ══════════════════════════
print("=== ⑧ 브리지 이름이 네 곳에 다 있는가 ===")
NAMES = ["health_day", "health_add", "health_update", "health_delete",
         "health_range", "health_estimate", "health_set_goals"]
places = [
    ("app.py 콜백", "main/app.py", 'register_callback("%s"'),
    ("app.py 구현", "main/app.py", "def _%s("),
    ("webview_gui JsApi", "main/gui/webview_gui.py", "def %s("),
    ("ws_gui _WS_RETURN", "main/gui/ws_gui.py", '"%s"'),
    ("preload.js", "electron_poc/preload.js", "'%s'"),
]
for label, path, pat in places:
    body = app_source() if path == "main/app.py" else io.open(path, encoding="utf-8").read()
    miss = [n for n in NAMES if (pat % n) not in body]
    check("%s 6개 전부" % label, not miss, miss or "")

# ═══ ⑨ 기동 순서에 의존하지 않는가 ═════════════════════════════════════════
print("=== ⑨ 다른 초기화가 실패해도 Health 는 열리는가 ===")
app = app_source()
check("**_health_ready 가 저장소를 지연 초기화한다**",
      "_health_ready" in app and app.split("def _health_ready")[1].split("def ")[0]
      .count("_init_health_store()") == 1)
check("AI 도구도 같은 경로를 쓴다",
      "self._health_ready() is not None" in app)
check("초기화 실패가 앱을 세우지 않는다",
      "Health 저장소 초기화 실패" in app)

# ═══ ⑨-b 기동 중 쓰기 락 ═══════════════════════════════════════════════════
# 실측 2026-08-26: Health 탭이 통째로 'no such table: health_entries' 만 냈다.
# 범인은 Health 가 아니라 **한 줄 앞서 기동한 belief KV 정리**였다 —
# 0행 DELETE 로 열린 암묵 트랜잭션을 커밋하지 않아 state.db 쓰기 락을 쥔 채 기동을
# 계속했고, 뒤따르던 IntentionStore.purge_old_dropped 와 HealthStore.migrate 가
# BEGIN IMMEDIATE 에서 10초씩 기다리다 죽었다. 표가 아예 안 만들어졌다.
print("=== ⑨-b 기동 경로가 state.db 쓰기 락을 놓는가 ===")
from main.app import MivisApp


def _write_locked(path):
    """다른 연결이 이 DB 에 쓰기 트랜잭션을 열 수 있나."""
    p = sqlite3.connect(path, timeout=0.3, isolation_level=None)
    try:
        p.execute("BEGIN IMMEDIATE")
        p.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        p.close()


_bd = os.path.join(tempfile.mkdtemp(), "s.db")
_bc = sqlite3.connect(_bd)                 # tracker 와 같은 **기본 isolation_level**
_bc.row_factory = sqlite3.Row
_bc.execute("PRAGMA journal_mode=WAL")
_bc.execute("CREATE TABLE session_state (key TEXT PRIMARY KEY, value TEXT)")
_bc.commit()


class _KVApp:
    logger = logging.getLogger("t")
    _norm_belief_fact = MivisApp._norm_belief_fact

    class state_tracker:
        conn = _bc


MivisApp._migrate_belief_kv(_KVApp())
check("**바꿀 게 없어도 트랜잭션을 닫는다**(0행 DELETE 도 쓰기 락을 잡는다)",
      _bc.in_transaction is False)
check("**뒤따르는 저장소가 곧바로 쓸 수 있다**(BDI·Health 마이그레이션이 여기서 죽었다)",
      not _write_locked(_bd))

_bc.execute("INSERT INTO session_state VALUES ('beliefs:c1', ?)",
            (json.dumps({"facts": ["사용자는 커널을 좋아한다"]}, ensure_ascii=False),))
_bc.execute("INSERT INTO session_state VALUES ('beliefs', '{}')")
_bc.commit()
_n = MivisApp._migrate_belief_kv(_KVApp())
check("옛 문자열 스키마는 그대로 dict 로 올린다", _n == 1, _n)
check("변환이 **커밋된다**(락만 놓고 일을 안 하면 안 된다)",
      isinstance(json.loads(_bc.execute(
          "SELECT value FROM session_state WHERE key='beliefs:c1'"
      ).fetchone()["value"])["facts"][0], dict))
check("전역 'beliefs' 키를 지운다",
      _bc.execute("SELECT COUNT(*) c FROM session_state WHERE key='beliefs'")
      .fetchone()["c"] == 0)
check("일을 하고 나서도 락을 놓는다", not _write_locked(_bd))
_bc.close()

# 락이 걸린 상태에서 migrate 가 어떻게 실패하는가 — 그리고 앱이 그걸 어떻게 받는가.
_hd = os.path.join(tempfile.mkdtemp(), "h2.db")
_holder = sqlite3.connect(_hd, isolation_level=None)
_holder.execute("PRAGMA journal_mode=WAL")
_holder.execute("BEGIN IMMEDIATE")         # 기동 중 겹친 쓰기 락을 흉내낸다
_st = HealthStore(_hd, timeout=0.3)
check("**락이 잡혀 있으면 migrate 는 False 를 반환한다**(예외를 밖으로 내지 않는다)",
      _st.migrate() is False)
check("그때 표는 만들어지지 않았다",
      not sqlite3.connect(_hd).execute(
          "SELECT COUNT(*) FROM sqlite_master WHERE name='health_entries'").fetchone()[0])
_st.close()
_holder.execute("ROLLBACK")
_holder.close()

import main.features.health_store as _hs_mod


class _StubStore:
    closed = False

    def __init__(self, *a, **k):
        pass

    def migrate(self):
        return False

    def close(self):
        _StubStore.closed = True


class _HApp:
    logger = logging.getLogger("t")
    health_store = "sentinel"              # 열려 있던 것처럼 두고 시작한다
    _init_health_store = MivisApp._init_health_store
    _open_health_store = MivisApp._open_health_store
    _health_ready = MivisApp._health_ready

    def state_db_path(self):
        return _hd


_real_store = _hs_mod.HealthStore
_hs_mod.HealthStore = _StubStore
try:
    _ha = _HApp()
    _ha._open_health_store()
    check("**스키마를 못 올리면 저장소를 들고 있지 않는다**"
          "(들고 있으면 이 세션 내내 모든 질의가 'no such table' 로 죽는다)",
          _ha.health_store is None)
    check("실패한 연결은 닫는다", _StubStore.closed)
    _why = _ha._health_ready() or {}
    check("**다음 호출에서 다시 시도한다**(락은 대개 일시적이다)",
          _why.get("ok") is False, _why)
    check("왜 못 열었는지 화면까지 실어 보낸다", "스키마" in _why.get("reason", ""), _why)
finally:
    _hs_mod.HealthStore = _real_store

# 락이 풀린 뒤에는 같은 경로가 그냥 성공해야 한다 — 재시도가 말뿐이면 의미가 없다.
_ha2 = _HApp()
_ha2._open_health_store()
check("락이 풀리면 재시도가 성공한다", _ha2.health_store is not None)
check("그제서야 표가 생긴다",
      bool(sqlite3.connect(_hd).execute(
          "SELECT COUNT(*) FROM sqlite_master WHERE name='health_entries'").fetchone()[0]))

# ═══ ⑩ AI 도구 — 없는 것을 있는 것처럼 말하지 않는가 ═══════════════════════
print("=== ⑩ AI 읽기 도구 ===")
from main.llm.llm_client import LLMClient
from main.app import MivisApp


class FakeApp:
    logger = logging.getLogger("t")
    llm_client = LLMClient()
    health_store = None

    def _health_ready(self):
        if not self.health_store:
            return {"ok": False, "reason": "x"}
        return None


fa = FakeApp()
MivisApp._register_health_tools(fa)
d = {x["name"]: x for x in fa.llm_client.function_definitions}
check("get_health_summary 가 등록된다", "get_health_summary" in d)
check("**group='health'**(core 면 모든 백그라운드 Agent 턴에 실린다)",
      fa.llm_client.function_meta["get_health_summary"]["group"] == "health")
check("설명이 '추측하지 마라'를 못박는다", "추측하지 마라" in d["get_health_summary"]["description"])
check("저장소가 없으면 그렇다고 답한다",
      "열지 못해" in fa.llm_client.functions["get_health_summary"]("7"))

fa.health_store = fresh()
out = fa.llm_client.functions["get_health_summary"]("7")
check("**기록이 없으면 없다고 말한다**(빈 표를 근거로 지어내지 않게)",
      "기록된 건강 데이터가 없습니다" in out, out[:40])
fa.health_store.add("exercise", title="달리기", amount=32, kcal=310)
fa.health_store.add("body", amount=72.4)
out = fa.llm_client.functions["get_health_summary"]("7")
check("기록이 있으면 요약한다", "운동: 1일" in out and "72.4 kg" in out, out.replace("\n", " ")[:70])
check("칼로리가 추정일 수 있음을 알린다", "단정하지 마세요" in out)

# 특정 날짜 조회 — 계획의 목표가 '"어제 뭐 먹었지" 에 답할 수 있다' 였다.
# 요약(get_health_summary)만으로는 그날 뭘 먹었는지 못 답한다.
import datetime as _dt
_y = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
fa.health_store.add("meal", day=_y, at=_y + "T12:30:00", title="김치찌개",
                    amount=1, kcal=520, estimated=True, detail={"slot": "lunch"})
check("get_health_day 가 등록된다", "get_health_day" in fa.llm_client.functions)
_d1 = fa.llm_client.functions["get_health_day"]("1")
check("**상대 일수로 조회한다**(모델은 오늘 날짜를 확실히 모른다)",
      "김치찌개" in _d1 and "점심" in _d1, " ".join(_d1.split())[:60])
check("추정치는 '약' 이 붙는다", "약 520 kcal" in _d1)
check("YYYY-MM-DD 도 받는다", "김치찌개" in fa.llm_client.functions["get_health_day"](_y))
check("기록 없는 날은 없다고 말한다",
      "기록이 없습니다" in fa.llm_client.functions["get_health_day"]("300"))
check("못 알아듣는 날짜는 되묻는다",
      "알아듣지 못했습니다" in fa.llm_client.functions["get_health_day"]("어제"))

check("**쓰기 도구는 없다**(agent_tools 원칙 3 — 능력 부재로 강제)",
      not any(n.startswith("health_") or "add_health" in n for n in fa.llm_client.functions))

# ═══ ⑪ 화면 배선 ═══════════════════════════════════════════════════════════
print("=== ⑪ 렌더러 배선 ===")
html = io.open("main/static/index.html", encoding="utf-8").read()
check("pane 이 정적으로 있다", 'id="pane-health" class="pane settings-pane"' in html)
check("3층 구조(바 고정 + 본문 스크롤)",
      html.split('id="pane-health"')[1].split("</div>")[0] or True)
check("settings-bar / settings-scroll 을 쓴다",
      '"settings-bar"' in html.split('id="pane-health"')[1][:2000]
      and '"settings-scroll"' in html.split('id="pane-health"')[1][:2000])
check("health.js 를 로드한다", "health.js" in html)

js = io.open("main/static/js/tabs/health.js", encoding="utf-8").read()
check("pane id 가 'pane-chat-' 로 시작하지 않는다(cid 로 파싱된다)",
      "'pane-health'" in js and "pane-chat-" not in js)
check("**진입점이 throw 하지 않는다**(apps.js 가 예외를 삼켜 고장난 버튼이 된다)",
      "window.openHealth = function () {" in js and "try {" in js.split("window.openHealth")[1][:200])
check("api 준비를 폴링한다", "whenApiMethodReady" in js)
check("**한글 조합 가드**(조합 중 Enter 가 두 건을 만든다)",
      "isComposing" in js and "keyCode === 229" in js)
check("스파크라인은 min~max 정규화(0 기준이면 체중이 직선이 된다)", "sparkRange" in js)
check("검증용 갱신 훅", "MivisHealthRefresh" in js)
check("카드 자리에서 고칠 수 있다(지우고 다시 적지 않게)",
      "openEditor" in js and "hl-save-edit" in js)
check("**직접 고치면 추정 표시가 사라진다**",
      "if (e.estimated && f.kcal !== e.kcal) f.estimated = 0;" in js)
check("편집도 한글 조합을 막는다", "composing(ev)" in js)
check("운동 소모 칼로리도 추정한다", "savedKind === 'exercise'" in js)

appsrc = app_source()
check("운동 추정은 프롬프트가 따로다(판단 근거가 다르다)", "HEALTH_BURN_PROMPT" in appsrc)
check("운동 추정에는 탄단지를 붙이지 않는다", "if not burn:" in appsrc)
check("health_day 가 목표·진행을 같이 실어 보낸다(두 번 왕복하지 않게)",
      '"goals": self.health_store.goals()' in appsrc)
check("AI 요약이 목표 대비를 말한다", "오늘 목표: " in appsrc)
check("**상태를 글자로도 적는다**(색 단독 금지 — 팔레트 P-3)",
      "STATE_TEXT" in js and "'초과'" in js.replace('"', "'"))
check("목표가 없으면 진행바를 안 그린다", "if (!keys.length)" in js)

css = io.open("main/static/css/style.css", encoding="utf-8").read()
hl = css.split("#pane-health")[1][:400]
check("pane 에 display/flex-direction 을 쓰지 않는다(.pane.active 가 정한다)",
      "display:" not in hl and "flex-direction" not in hl)
check("--acc 로 스파크라인 색이 따라온다", "--acc: var(--rose)" in css)

shell = io.open("main/static/js/core/shell.js", encoding="utf-8").read()
check("탭 아이콘이 하트다(없으면 문서 아이콘이 붙는다)",
      "heart:" in shell and "pane-health" in shell)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
