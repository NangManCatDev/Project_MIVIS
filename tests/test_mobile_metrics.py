# -*- coding: utf-8 -*-
"""턴 예산 + BDI 레일 — 계측기가 계측기인지.

이 층에서 조용히 잘못될 수 있는 것들:
  ① 못 잰 구간을 0 으로 채우면 화면에서 "빨랐다"로 읽힌다. 안 잰 것은 null 이어야 한다.
  ② tx 는 폰 시계 − PC 시계다. 기기 시계가 어긋나면 음수·거대값이 나오는데 그걸
     지연으로 보고하면 계측기가 아니라 소설이다.
  ③ 레일이 매 턴 같은 모양이면 정보량이 0 이다(§6.4). 그런데 **모든 턴을 앰버로**
     칠해도 똑같이 정보량이 0 이다 — 이 레포의 정상 턴은 BEL 을 두 번 지난다
     (턴 중 주입 belief_load, 턴 후 추출 belief_extract). 그걸 재계획으로 세면 안 된다.
  ④ 매핑한 단계 이름이 본체(app.py)에 실제로 없으면 레일은 영원히 '유휴'다.
"""
import io
import json
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from _appsrc import app_source  # main/app.py + main/app_parts/*.py

import os
_STATE = tempfile.mkdtemp(prefix="mivis-metricstest-")
os.environ["MIVIS_STATE_DIR"] = _STATE     # 실데이터 격리

from main.mobile.mobile_metrics import (
    TurnBudget, BdiRail, MetricsStore, rail_from_trace, register,
    TRACE_TO_RAIL, TRACE_PENDING, TRACE_IGNORED, STAGES, DEADLINE_MS, RING_TURNS,
)

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "m" * 40


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


class Clock:
    """주입 시계 — sleep 없이 결정적으로 시간을 흘린다."""

    def __init__(self, t0=1000.0):
        self.t = float(t0)

    def __call__(self):
        return self.t

    def tick(self, ms):
        self.t += ms / 1000.0


print("\n[1] 턴 예산 — 못 잰 구간은 0 이 아니라 null 인가")

c, w = Clock(), Clock(1_700_000_000.0)
b = TurnBudget(clock=c, wall=w)
b.start("t1")
c.tick(240); b.mark("llm")          # 첫 토큰까지
c.tick(310); b.mark("tts")          # 첫 오디오까지
r = b.finish()

check("잰 구간은 실측이 그대로 남는다", (r["llm"], r["tts"]) == (240.0, 310.0), r)
check("★ 못 잰 구간은 null 이다(0 은 '빨랐다'로 읽힌다)",
      r["tx"] is None and r["stt"] is None and r["play"] is None, r)
check("총합은 잰 것의 합", r["total"] == 550.0, r["total"])
check("부분값임을 말한다(폰이 800ms 통과로 착각하지 않게)",
      r["partial"] is True and set(r["missing"]) == {"tx", "stt", "play"}, r)
check("계약대로 키가 다 있다",
      set(["turn_id", "total", "over"] + list(STAGES)) <= set(r.keys()), sorted(r.keys()))
check("turn_id 를 그대로 돌려준다", r["turn_id"] == "t1", r)

b2 = TurnBudget(clock=c, wall=w)
check("start 없이 finish 하면 값을 지어내지 않는다(None)", b2.finish() is None)

b3 = TurnBudget(clock=c, wall=w); b3.start("t2")
c.tick(100); b3.mark("llm")
c.tick(999); b3.mark("llm")          # 배선 실수: 델타마다 mark
check("★ 같은 구간 재측정은 무시한다(뒤 값이 앞 구간을 삼키지 않게)",
      b3.finish()["llm"] == 100.0)

b4 = TurnBudget(clock=c, wall=w); b4.start("t3")
b4.mark("stt", ms=180)               # 폰이 잰 값(서버는 잴 수 없다)
check("폰이 잰 구간은 값으로 받아 적는다", b4.finish()["stt"] == 180.0)


print("\n[2] tx — 기기 시계가 어긋나면 지연으로 보고하지 않는가")

def tx_of(offset_ms):
    cc, ww = Clock(), Clock(1_700_000_000.0)
    bb = TurnBudget(clock=cc, wall=ww)
    bb.start("t", sent_at_ms=ww() * 1000.0 - offset_ms)
    return bb.finish()

r = tx_of(42)
check("정상 범위는 그대로 잰다", r["tx"] == 42.0, r["tx"])
r = tx_of(-500)                      # 폰 시계가 PC 보다 앞섬 → 음수
check("★ 음수는 null 로 떨어뜨린다", r["tx"] is None, r["tx"])
check("왜 버렸는지 남긴다(다음 사람이 '전송 0ms'를 믿지 않게)", "앞선다" in r["note"], r["note"])
r = tx_of(60_000)                    # 60초 = 전송이 아니라 시계 오차
check("★ 비상식적으로 큰 값도 null", r["tx"] is None, r["tx"])
check("그 이유도 남긴다", "어긋" in r["note"], r["note"])
check("발신 시각이 아예 없으면 조용히 null", TurnBudget().start("t").finish()["tx"] is None)


print("\n[3] 데드라인 — 800ms")

cc = Clock()
bb = TurnBudget(clock=cc, wall=Clock(1_700_000_000.0)); bb.start("t")
cc.tick(500); bb.mark("llm")
cc.tick(299); bb.mark("tts")
check("799ms 는 초과가 아니다", bb.finish()["over"] is False)

cc = Clock()
bb = TurnBudget(clock=cc, wall=Clock(1_700_000_000.0)); bb.start("t")
cc.tick(500); bb.mark("llm")
cc.tick(400); bb.mark("tts")
r = bb.finish()
check("900ms 는 초과다(총합 적색)", r["over"] is True and r["total"] == 900.0, r)
check("데드라인이 설계서 값(800)", DEADLINE_MS == 800.0, DEADLINE_MS)


print("\n[4] BDI 레일 — 이름 점등이 아니라 실제 분기를 담는가")

rail = BdiRail(clock=Clock())
rail.enter("BEL", "펌프 상태 인출"); rail.enter("DES", "응답 계획"); rail.enter("INT", "응답 생성")
s = rail.snapshot()
check("정상 경로는 BEL ▸ DES ▸ INT",
      [(e["stage"], e["loops"], e["kind"]) for e in s["path"]]
      == [("BEL", 1, "ok"), ("DES", 1, "ok"), ("INT", 1, "ok")], s["path"])
check("작업 설명은 마지막 것", s["op"] == "응답 생성", s["op"])

rail = BdiRail(clock=Clock())
rail.enter("BEL"); rail.enter("DES"); rail.loop("DES"); rail.loop("DES", "계획 2회 수정")
d = rail.snapshot()["path"][1]
check("재계획은 loops 로 세고 앰버로 칠한다(§6.4 DES×3)",
      (d["loops"], d["kind"]) == (3, "warn"), d)

rail = BdiRail(clock=Clock())
rail.enter("BEL"); rail.enter("DES"); rail.enter("INT")
rail.fallback("INT", "로그 없음 → 캐시로 대체")
i = rail.snapshot()["path"][2]
check("★ 폴백은 bad + loops 증가(§6.4 INT×2)", (i["loops"], i["kind"]) == (2, "bad"), i)
check("이유가 곧 화면의 작업 설명", rail.snapshot()["op"] == "로그 없음 → 캐시로 대체")
rail.enter("INT", "그 뒤 정상 진입")
check("★ 한 번 폴백한 단계는 되돌리지 않는다(그 사실은 안 없어진다)",
      rail.snapshot()["path"][2]["kind"] == "bad")

rail = BdiRail(clock=Clock())
check("아무 일도 없으면 빈 경로(폰이 '유휴'를 띄운다)",
      rail.snapshot() == {"path": [], "op": "", "ms": 0}, rail.snapshot())
check("모르는 단계는 무시한다(예외로 통화를 깨지 않는다)", rail.enter("XXX") is False)
check("별칭을 받아 준다(belief/b/BEL)",
      rail.enter("belief") and rail.snapshot()["path"][0]["stage"] == "BEL")

ck = Clock()
rail = BdiRail(clock=ck)
rail.enter("BEL"); ck.tick(612); rail.end(); ck.tick(5000)
check("총 ms 는 종료 시점에 얼어붙는다(끝난 턴이 계속 자라지 않게)",
      rail.snapshot()["ms"] == 612, rail.snapshot()["ms"])


print("\n[5] 본체 trace → 레일 — 정상 턴을 재계획으로 오인하지 않는가")

# app.py 가 실제로 남기는 한 턴(주입 패스 + 답변 + 비동기 추출 패스).
NORMAL = [
    {"stage": "receive", "ms": 0, "summary": "사용자 메시지 수신"},
    {"stage": "belief_load", "ms": 3, "summary": "belief 4개 주입"},
    {"stage": "intention_load", "ms": 5, "summary": "활성 의도 없음(의도 도구 4개 제외)"},
    {"stage": "llm_call", "ms": 6, "summary": "LLM 스트리밍 호출"},
    {"stage": "first_token", "ms": 380, "summary": "첫 토큰까지 374ms"},
    {"stage": "stream", "ms": 900, "summary": "응답 스트리밍 완료"},
    {"stage": "state_update_ai", "ms": 905, "summary": "AI 메시지 상태 기록"},
    {"stage": "proactive_eval", "ms": 907, "summary": "후속발화 없음"},
    {"stage": "belief_extract", "ms": 1500, "summary": "B→D→I 1콜 추출"},
    {"stage": "belief_persist", "ms": 1600, "summary": "belief 5개 저장"},
    {"stage": "reconsider", "ms": 1610, "summary": "변화 없음"},
]
s = rail_from_trace(NORMAL).snapshot()
kinds = {e["stage"]: (e["loops"], e["kind"]) for e in s["path"]}
check("★ 정상 턴은 전부 ok 다(BEL 을 두 번 지나도 재계획이 아니다)",
      all(v == (1, "ok") for v in kinds.values()), kinds)
check("BEL 과 INT 가 켜진다", set(kinds) == {"BEL", "INT"}, kinds)
check("★ DES 는 안 켜진다 — 이 레포엔 desire trace 단계가 없다(없는 걸 켜지 않는다)",
      "DES" not in kinds, kinds)
check("총 ms 는 trace 의 누적값", s["ms"] == 1610, s["ms"])
check("작업 설명은 마지막 BDI 단계의 요약", s["op"] == "변화 없음", s["op"])

REPLAN = NORMAL[:-1] + [{"stage": "reconsider", "ms": 1700,
                         "summary": "int_7→재계획필요(desire 변경)"}]
kinds = {e["stage"]: (e["loops"], e["kind"]) for e in rail_from_trace(REPLAN).snapshot()["path"]}
check("★ 재숙고가 '재계획필요'를 내면 INT 가 앰버가 된다",
      kinds["INT"] == (2, "warn"), kinds)
check("그때 BEL 은 그대로 정상", kinds["BEL"] == (1, "ok"), kinds)

FALLBACK = NORMAL[:8] + [
    {"stage": "belief_extract", "ms": 1500, "summary": "B→D→I 1콜 추출"},
    {"stage": "belief_extract", "ms": 2600, "summary": "사실 추출 호출(3콜)"},
    {"stage": "belief_persist", "ms": 2700, "summary": "belief 5개 저장"},
]
s = rail_from_trace(FALLBACK).snapshot()
bel = [e for e in s["path"] if e["stage"] == "BEL"][0]
check("★ 1콜 실패 → 3콜 폴백을 적색으로 잡는다", (bel["loops"], bel["kind"]) == (2, "bad"), bel)
check("이유를 op 에 적는다", "폴백" in s["op"], s["op"])

ONLY3 = NORMAL[:8] + [{"stage": "belief_extract", "ms": 1500, "summary": "사실 추출 호출(3콜)"}]
bel = [e for e in rail_from_trace(ONLY3).snapshot()["path"] if e["stage"] == "BEL"][0]
check("처음부터 3콜 설정이면 폴백이 아니다(설정과 사고를 구분한다)",
      (bel["loops"], bel["kind"]) == (1, "ok"), bel)

check("빈 trace 는 빈 레일", rail_from_trace([]).snapshot()["path"] == [])
check("모르는 단계가 섞여도 죽지 않는다",
      rail_from_trace([{"stage": "새단계", "ms": 1}]).snapshot()["path"] == [])


print("\n[6] 저장소 — 링버퍼·통화 이벤트·SSE 큐")

c, w = Clock(), Clock(1_700_000_000.0)
st = MetricsStore(state_dir=Path(_STATE), clock=c, wall=w)
CID = "cid-1"

st.observe_event(CID, "user_said", {"turn_id": "t1"})
c.tick(300); st.observe_event(CID, "answer_start", {})
c.tick(50);  st.observe_event(CID, "answer_delta", {"text": "안"})   # 무시돼야 한다
c.tick(200); st.observe_event(CID, "answer_end", {})
c.tick(150); st.observe_event(CID, "audio", {"seq": 1})
c.tick(80);  st.observe_event(CID, "audio", {"seq": 2})              # 첫 조각만 센다

rows = st.recent(CID)
check("통화 이벤트 하나로 턴이 열리고 닫힌다", len(rows) == 1, rows)
check("llm = 첫 토큰까지", rows[0]["llm"] == 300.0, rows[0])
check("tts = 첫 오디오까지(두 번째 조각은 안 센다)", rows[0]["tts"] == 400.0, rows[0])
check("★ 서버가 못 보는 구간(stt·play)은 null 로 남는다",
      rows[0]["stt"] is None and rows[0]["play"] is None, rows[0])
check("발신 시각이 없으므로 tx 도 null", rows[0]["tx"] is None, rows[0])

evs = st.to_events()
names = [n for n, _ in evs]
check("SSE 로 turn_budget 이 나간다", "turn_budget" in names, names)
check("이벤트에 cid 가 실린다(게이트웨이가 어느 통화인지 알게)",
      all(p.get("cid") == CID for _, p in evs), evs[:1])
check("★ 꺼내 가면 큐가 빈다(같은 턴을 두 번 보내지 않게)", st.to_events() == [])

st.rail(CID).enter("BEL", "사실 인출")
evs = st.to_events(CID)
check("레일 변경도 이벤트로 나간다", [n for n, _ in evs] == ["bdi_rail"], evs)
check("레일 이벤트 모양이 계약대로",
      set(evs[0][1]) == {"cid", "path", "op", "ms"}, evs[0][1])

st.begin_turn(CID, "t2", sent_at_ms=w() * 1000.0 - 30)
check("tx 는 발신 시각을 받으면 그때 잰다", st._slot(CID)["budget"].has("tx"))
st.begin_turn(CID, "t3")                     # t2 를 열어 둔 채 다음 턴
rows = st.recent(CID)
check("★ 열린 채 버려지지 않는다(부분값이라도 내보낸다)",
      len(rows) == 2 and rows[0]["turn_id"] == "t2", [r["turn_id"] for r in rows])
check("왜 부분인지 말한다", "미완" in rows[0]["note"], rows[0]["note"])

check("폰이 잰 값은 turn_id 가 맞아야 받는다",
      st.report_client(CID, "t3", play=45) and not st.report_client(CID, "없는턴", play=99))
st.finish_turn(CID)
check("play 가 채워진다", st.recent(CID)[0]["play"] == 45.0, st.recent(CID)[0])

for i in range(RING_TURNS + 10):
    st.begin_turn(CID, "x%d" % i); st.finish_turn(CID)
check("링버퍼가 무한히 자라지 않는다", len(st.recent(CID, 999)) == RING_TURNS,
      len(st.recent(CID, 999)))
check("기본 20개만 준다", len(st.recent(CID)) == 20)
check("새 턴이 앞", st.recent(CID)[0]["turn_id"] == "x%d" % (RING_TURNS + 9))
check("모르는 대화는 빈 목록(404 아님 — '아직 없음'과 구분할 이유가 없다)",
      st.recent("없는cid") == [])

log = Path(_STATE) / "metrics" / "turn_budget.jsonl"
check("사후 분석용으로 한 줄씩 남긴다(§11 미결 4·5 는 실측 표본을 요구한다)", log.exists())
first = json.loads(io.open(log, encoding="utf-8").readline())
check("남긴 줄에 cid 와 구간이 다 있다",
      first.get("cid") == CID and "llm" in first, first)


print("\n[7] 배선 — 본체에 그 단계가 실제로 있는가")

appsrc = app_source()
live = [k for k in TRACE_TO_RAIL if k not in TRACE_PENDING]
missing = [k for k in live if ('"%s"' % k) not in appsrc]
check("★ 매핑한 단계 이름이 app.py 에 실제로 있다(오타 하나면 영원히 '유휴')",
      not missing, "없는 이름: " + str(missing))
check("무시 목록도 실재하는 단계다",
      not [k for k in TRACE_IGNORED if ('"%s"' % k) not in appsrc])

# ⚠ 이 검사는 '아직 없다'를 못 박는다. app.py 가 desire 단계를 남기기 시작하면
#   여기가 **실패해서** 알려 준다 — 그때 TRACE_PENDING 에서 빼고 리포트를 고치면 된다.
still_missing = [k for k in TRACE_PENDING if ('"%s"' % k) not in appsrc]
check("★ DES 훅은 아직 없다(있는 척하는 API 를 만들지 않았다)",
      sorted(still_missing) == sorted(TRACE_PENDING), "생긴 단계: " +
      str([k for k in TRACE_PENDING if k not in still_missing]))
check("본체가 턴 흐름을 이미 내보낸다(레일의 재료)",
      "def get_last_turn_trace" in appsrc and '"steps": list(' in appsrc)
check("통화가 답변 델타를 관찰자로 흘린다(llm 구간의 재료)",
      '_tap(cid, "answer_delta"' in appsrc)

callsrc = io.open("main/mobile/call_session.py", encoding="utf-8").read()
check("통화가 첫 오디오를 알린다(tts 구간의 재료)",
      'session.emit("audio", seq=seq' in callsrc)
# tx 는 오래 null 이었다 — `/say` 계약에 폰의 발신 시각이 없어서 서버가 잴 방법이
# 아예 없었기 때문이다. 지금은 선택 필드 sent_at_ms 를 받아 begin_turn 으로 넘긴다.
# ⚠ 판정(음수·거대값·숫자 아님)은 여기 _set_tx 한 곳에서만 한다. 게이트웨이가 자기
#   나름의 상한을 또 두면 두 규칙이 언젠가 갈린다.
gwsrc = io.open("main/mobile/mobile_gateway.py", encoding="utf-8").read()
check("★ /say 가 폰의 발신 시각을 받는다(이게 없으면 tx 는 영원히 null)",
      'body.get("sent_at_ms")' in gwsrc)
check("받은 값을 예산 시작으로 넘긴다", "begin_turn(cid, turn_id or \"\", sent_at_ms=" in gwsrc)
check("시계 오차 판정은 이 모듈에만 있다(규칙이 두 군데면 갈린다)",
      "MAX_TX_MS" not in gwsrc)


print("\n[8] 라우트 — 문이 잠겨 있는가")

try:
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    _HAS_FASTAPI = True
except Exception as e:
    _HAS_FASTAPI = False
    print("  --   FastAPI 가 없어 라우트 검사를 건너뜀 (%s)" % e)

if _HAS_FASTAPI:
    def _auth(request):
        got = request.headers.get("authorization") or ""
        if got != "Bearer " + TOKEN:
            raise HTTPException(status_code=401, detail="unauthorized")

    api = FastAPI()
    reg = {}
    deps = SimpleNamespace(auth=_auth, app=None, calls=None,
                           state_dir=lambda: Path(_STATE), character=lambda: "",
                           registry=reg)
    store = register(api, deps)
    client = TestClient(api)
    H = {"Authorization": "Bearer " + TOKEN}

    check("register 가 store 를 돌려준다", isinstance(store, MetricsStore))
    check("registry 에 자기 store 를 넣는다", reg.get("metrics") is store)

    check("토큰 없이는 401", client.get("/v1/metrics/turn/c1").status_code == 401)
    check("틀린 토큰도 401",
          client.get("/v1/metrics/turn/c1",
                     headers={"Authorization": "Bearer nope"}).status_code == 401)

    r = client.get("/v1/metrics/turn/c1", headers=H)
    check("★ 경로 인자가 살아 있다(422 면 애노테이션이 전역에서 안 풀린 것)",
          r.status_code == 200, r.text)
    check("빈 대화는 빈 목록", r.json()["turns"] == [], r.json())
    check("데드라인도 함께 준다(폰이 눈금을 그린다)", r.json()["deadline_ms"] == 800.0)

    store.begin_turn("c1", "t1"); store.mark("c1", "llm", 210); store.finish_turn("c1")
    r = client.get("/v1/metrics/turn/c1?limit=5", headers=H).json()
    check("턴이 목록에 뜬다", len(r["turns"]) == 1 and r["turns"][0]["llm"] == 210.0, r)
    check("limit 를 받는다",
          len(client.get("/v1/metrics/turn/c1?limit=1", headers=H).json()["turns"]) == 1)

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
