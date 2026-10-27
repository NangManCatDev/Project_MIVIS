# -*- coding: utf-8 -*-
"""활동 이벤트 저장소 — 피드가 조용히 거짓말을 하는 자리들.

이 층에서 조용히 잘못될 수 있는 것들:
  ① 메모리에만 담으면 껐다 켠 순간 "어제 온 알림"이 없어진다 — 피드가 아니라 토스트가 된다.
  ② 모르는 분류·모르는 action 은 폰에서 예외가 아니라 **무채색 카드와 먹통 버튼**이 된다.
     저장 단계에서 안 막으면 아무도 원인을 못 찾는다.
  ③ 푸시(FCM)가 터졌다고 publish 가 실패하면, 폰이 나중에 접속해도 그 일은 없던 일이 된다.
  ④ `/v1/events/state` 를 `/v1/events/{id}` 뒤에 등록하면 'state' 가 id 로 먹혀
     동기화 경로가 영원히 404 다.
  ⑤ ts 정밀도를 초로 깎으면 같은 초에 난 두 번째 이벤트가 `since` 조회에서 **영영** 빠진다.
  ⑥ 증분 커서를 '이벤트 시각'으로 잡으면 과거 시각을 달고 뒤늦게 들어온 이벤트가
     `?since=<마지막 ts>` 응답에서 **영영** 빠진다 — 커서는 삽입 순번(seq)이어야 한다.
  ⑦ 라우트를 `async def` 로 두면 동기 SQLite 락을 쥔 동안 **같은 앱의 다른 경로까지**
     선다(통화·health 가 함께 멈춘다).
  ⑧ 저장되자마자 정리(trim)될 이벤트를 성공으로 답하고 푸시까지 깨우면, 폰은 웨이크를
     받고 인출할 때 404 를 본다.
"""
import json
import logging
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")

_STATE = tempfile.mkdtemp(prefix="mivis-eventtest-")
os.environ["MIVIS_STATE_DIR"] = _STATE      # 실데이터 격리(state_paths 가 이걸 본다)

from main.mobile.mobile_events import (MobileEventStore, register, CATS, DB_NAME,
                                MAX_ACTS, MAX_STATE_IDS)

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "t" * 40


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def refuses(fn, *a, **kw):
    """거절해야 하는 입력. 예외를 삼키고 '거절했는가'만 본다."""
    try:
        fn(*a, **kw)
        return False
    except ValueError:
        return True


def fresh(name="ev.db", **kw):
    p = Path(_STATE) / name
    if p.exists():
        p.unlink()
    return MobileEventStore(p, **kw)


print("\n[1] 계약 — 모르는 값을 저장 단계에서 거절하는가")

st = fresh()
for c in CATS:
    r = st.publish(c, "제목 " + c)
    check("분류 '%s' 를 받는다" % c, r["cat"] == c and r["unread"] is True, r)
check("분류가 넷뿐이다(색 매핑이 클라이언트에 있다)", list(CATS) == ["대화", "작업", "일정", "시스템"], CATS)
check("★ 모르는 분류는 거절한다(폰이 무채색으로 그린다)", refuses(st.publish, "알림", "제목"))
check("제목 없는 이벤트는 거절한다(알림으로 쓸 수 없다)", refuses(st.publish, "작업", "   "))

good = [("job:job_0819_nvram_diff", "결과 열기"), ("call:u_881", "통화 시작"),
        ("text", "텍스트로 답"), ("renew", "지금 갱신"), ("dismiss", "나중에")]
for act, label in good:
    r = st.publish("시스템", "액션 " + act, acts=[{"label": label, "kind": "", "action": act}])
    check("action '%s' 를 받는다" % act, r["acts"][0]["action"] == act, r["acts"])

check("★ 맨 'call' 은 거절한다(utteranceId 없이는 빈 세션이 열린다 — F-6)",
      refuses(st.publish, "대화", "t", acts=[{"label": "통화", "action": "call"}]))
check("'job:' 만 있고 id 가 없으면 거절",
      refuses(st.publish, "작업", "t", acts=[{"label": "열기", "action": "job:"}]))
check("모르는 action 은 거절한다(눌러도 아무 일 없는 버튼)",
      refuses(st.publish, "작업", "t", acts=[{"label": "열기", "action": "open"}]))
check("글자 없는 버튼은 거절한다",
      refuses(st.publish, "작업", "t", acts=[{"label": "", "action": "text"}]))
check("kind 는 prim 또는 빈 문자열",
      st.publish("작업", "t", acts=[{"label": "a", "kind": "prim", "action": "text"}])["acts"][0]["kind"] == "prim")
check("모르는 kind 는 거절한다(스타일 안 먹은 버튼으로 조용히 이상해진다)",
      refuses(st.publish, "작업", "t", acts=[{"label": "a", "kind": "danger", "action": "text"}]))
check("버튼 %d개까지(알림에 그만큼만 보인다)" % MAX_ACTS,
      refuses(st.publish, "작업", "t",
              acts=[{"label": str(i), "action": "text"} for i in range(MAX_ACTS + 1)]))

r = st.publish("작업", "v9 형태", acts=[["결과 열기", "prim", "job:A"]])
check("프로토타입의 3칸 배열도 받아 dict 로 저장한다(§7 이 정본)",
      r["acts"] == [{"label": "결과 열기", "kind": "prim", "action": "job:A"}], r["acts"])
check("레코드 모양이 §7.2 그대로다",
      set(r.keys()) == {"id", "cat", "ts", "unread", "title", "sub", "acts"}, sorted(r.keys()))
check("id 는 스스로 만든다", isinstance(r["id"], str) and len(r["id"]) > 3, r["id"])

bad = st.try_publish("없는분류", "제목")
check("★ try_publish 는 예외 대신 '못 했다'고 말한다(성공처럼 보이지 않게)",
      bad.get("ok") is False and bad.get("error"), bad)
check("try_publish 성공은 이벤트를 싣는다",
      st.try_publish("작업", "t")["event"]["cat"] == "작업")


print("\n[2] 영속 — 껐다 켜도 어제 알림이 남는가")

st2 = fresh("persist.db")
a = st2.publish("작업", "어제 일", sub="어제 22:10", ts="2026-08-18T22:10:00+09:00")
st2.publish("대화", "오늘 일", ts="2026-08-19T18:26:00+09:00")
st2.close()

again = MobileEventStore(Path(_STATE) / "persist.db")
check("★ 프로세스가 죽어도 남는다(안 남으면 피드가 아니라 토스트다)", again.count() == 2, again.count())
got = again.get(a["id"])
check("id 로 하나를 꺼낸다(FCM 으로 깨어난 뒤의 인출 경로 — §7.3)",
      got and got["title"] == "어제 일" and got["sub"] == "어제 22:10", got)
check("없는 id 는 None(없는 걸 있다고 하지 않는다)", again.get("nope") is None)
check("★ ts 가 오프셋을 지킨다(폰이 '22분 전'을 계산한다)",
      got["ts"] == "2026-08-18T22:10:00+09:00", got["ts"])

naive = again.publish("시스템", "오프셋 없이 들어온 시각", ts="2026-08-18T22:10:00")
check("★ 순진한 시각에는 이 PC 의 오프셋을 붙인다(UTC 로 읽히면 시간이 어긋난다)",
      len(naive["ts"]) > 19 and naive["ts"][19] in "+-", naive["ts"])
check("ISO 가 아닌 ts 는 거절한다", refuses(again.publish, "작업", "t", None, None, "어제쯤"))
again.close()


print("\n[3] 읽음 — 뱃지가 파생되는 그 수")

st3 = fresh("read.db")
e = [st3.publish("작업", "일 %d" % i) for i in range(4)]
check("새 이벤트는 미읽음으로 들어온다", st3.unread_count() == 4, st3.unread_count())
check("하나 읽으면 하나 준다", st3.mark_read(e[0]["id"]) and st3.unread_count() == 3)
check("이미 읽은 걸 또 읽어도 안전하다(폰이 재시도한다)",
      st3.mark_read(e[0]["id"]) and st3.unread_count() == 3)
check("★ 없는 id 는 False(처리했다고 하지 않는다)", st3.mark_read("nope") is False)
check("모두 읽음", st3.mark_all_read() == 3 and st3.unread_count() == 0)
check("정리는 목록에서 제거한다(F-4)",
      st3.dismiss(e[1]["id"]) and st3.count() == 3 and st3.get(e[1]["id"]) is None)
check("없는 걸 정리하면 False", st3.dismiss(e[1]["id"]) is False)
check("정리된 것은 미읽음 셈에서도 빠진다",
      st3.publish("대화", "새 일") and st3.dismiss(st3.list(limit=1)[0]["id"])
      and st3.unread_count() == 0, st3.unread_count())


print("\n[4] 목록 — 최신 우선 · 필터 · since · limit")

st4 = fresh("list.db")
base = datetime(2026, 8, 19, 12, 0, 0, tzinfo=timezone(timedelta(hours=9)))
mk = lambda cat, n: st4.publish(cat, "이벤트 %d" % n, ts=(base + timedelta(minutes=n)).isoformat())
old, mid, new = mk("작업", 1), mk("대화", 2), mk("작업", 3)

titles = [x["title"] for x in st4.list()]
check("★ 최신 우선(피드는 위가 새것이다)", titles == ["이벤트 3", "이벤트 2", "이벤트 1"], titles)
check("분류로 거른다", [x["title"] for x in st4.list(cat="작업")] == ["이벤트 3", "이벤트 1"])
check("모르는 분류로 물으면 빈 목록이 아니라 틀렸다고 한다(빈 목록과 구별되지 않는다)",
      refuses(st4.list, "알림"))
check("since 는 그 시각 이후만", [x["title"] for x in st4.list(since=old["ts"])] == ["이벤트 3", "이벤트 2"])
check("limit 이 듣는다", len(st4.list(limit=2)) == 2)
# ⚠ 예전엔 `max(1, …)` 이라 0 과 -1 이 1건을 돌려줬다. 0건을 물었는데 1건이 오면
# "새 게 있나"만 찔러 보려던 폰이 매번 한 건을 다시 그린다. 0 은 0 이다.
check("★ limit 0 은 0건이다(1건으로 올려 주지 않는다)", len(st4.list(limit=0)) == 0,
      len(st4.list(limit=0)))
check("음수 limit 도 0건", len(st4.list(limit=-1)) == 0, len(st4.list(limit=-1)))

# ⑤ 같은 초에 두 건 — ts 는 초까지만 나가지만 정렬 기준은 정밀도를 지켜야 한다.
st5 = fresh("prec.db")
p1 = st5.publish("작업", "먼저")
p2 = st5.publish("작업", "나중")
after = [x["title"] for x in st5.list(since=p1["ts"])]
check("★ 같은 초에 난 다음 이벤트가 since 조회에서 빠지지 않는다(누락보다 중복)",
      "나중" in after, (p1["ts"], p2["ts"], after))
check("ts 는 초까지만 내보낸다(§7.2 형식)", "." not in p1["ts"], p1["ts"])


print("\n[5] 구독 — 푸시가 죽어도 기록은 남는가")

st6 = fresh("sub.db")
seen = []
off = st6.subscribe(lambda rec: seen.append(rec["id"]))


def explode(rec):
    raise RuntimeError("FCM 이 죽었다")


st6.subscribe(explode)
r = st6.publish("대화", "먼저 말을 걸었다")
check("새 이벤트가 구독자에게 간다(푸시가 여기 붙는다)", seen == [r["id"]], seen)
check("★ 구독자가 터져도 publish 는 성공한다(기록이 사라지면 나중에도 없던 일이 된다)",
      st6.get(r["id"]) is not None and st6.count() == 1)

seen[:] = []
mutant = st6.subscribe(lambda rec: rec.update({"title": "바꿔치기"}))
r2 = st6.publish("작업", "원본")
check("구독자에게는 사본을 준다(원본을 흔들지 못하게)",
      st6.get(r2["id"])["title"] == "원본", st6.get(r2["id"]))
off()
mutant()
seen[:] = []
st6.publish("작업", "구독 해제 뒤")
check("구독을 뗄 수 있다", seen == [], seen)


print("\n[6] 스레드 — uvicorn 과 본체가 동시에 만져도 남는가")

st7 = fresh("thread.db")
errs = []


def spam(n):
    try:
        for i in range(10):
            st7.publish("작업", "t%d-%d" % (n, i))
    except Exception as e:               # sqlite 스레드 규칙 위반이면 여기서 잡힌다
        errs.append(repr(e))


ths = [threading.Thread(target=spam, args=(n,)) for n in range(8)]
[t.start() for t in ths]
[t.join() for t in ths]
check("★ 여러 스레드가 동시에 발행해도 예외가 없다(커넥션을 나눠 쓰지 않는다)", not errs, errs[:2])
check("80건이 전부 남는다", st7.count() == 80, st7.count())
check("id 가 겹치지 않는다", len({x["id"] for x in st7.list(limit=1000)}) == 80)

st8 = fresh("trim.db", max_events=5)
for i in range(9):
    st8.publish("작업", "n%d" % i, ts=(base + timedelta(minutes=i)).isoformat())
check("상한을 넘으면 오래된 것부터 버린다(원본은 PC 에 있다)", st8.count() == 5, st8.count())
check("남은 건 최신 쪽이다", [x["title"] for x in st8.list()][0] == "n8")


print("\n[7] 동기화 — 폰이 들고 있는 알림이 아직 유효한가 (F-6)")

st9 = fresh("state.db")
k = [st9.publish("작업", "s%d" % i) for i in range(3)]
st9.mark_read(k[1]["id"])
st9.dismiss(k[2]["id"])
res = st9.state([k[0]["id"], k[1]["id"], k[2]["id"], "없던놈"])
check("정리된 것과 모르는 것은 gone", res["gone"] == [k[2]["id"], "없던놈"], res)
check("PC 에서 읽은 것은 read", res["read"] == [k[1]["id"]], res)
check("아직 안 읽은 것은 아무 데도 안 낀다", k[0]["id"] not in res["gone"] + res["read"])
check("빈 요청은 빈 답", st9.state([]) == {"gone": [], "read": []})
check("★ id 를 너무 많이 주면 거절한다(SQLite 바인딩 변수 상한 999)",
      refuses(st9.state, ["x%d" % i for i in range(MAX_STATE_IDS + 1)]))


print("\n[8] 라우트 — 문이 잠겼는가 · 경로가 맞는가")

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

api = FastAPI()


def _auth(request):
    got = request.headers.get("authorization") or ""
    if not got.lower().startswith("bearer ") or got[7:].strip() != TOKEN:
        raise HTTPException(status_code=401, detail="unauthorized")


@api.exception_handler(HTTPException)
async def _err(request, exc):
    return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)


route_state = Path(_STATE) / "routes"
route_state.mkdir(exist_ok=True)
deps = SimpleNamespace(auth=_auth, app=None, calls=None,
                       state_dir=lambda: route_state,
                       character=lambda: "", registry={})
store = register(api, deps)
check("register 가 store 를 돌려준다", isinstance(store, MobileEventStore))
check("store 를 registry 에 올려 둔다(푸시 모듈이 꺼내 간다)",
      deps.registry.get("events") is store, deps.registry)
check("DB 가 state_dir 아래 mobile_events.db 다",
      store.db_path == route_state / DB_NAME, store.db_path)

# 본체가 먼저 세워 둔 저장소가 있으면 그걸 써야 한다 — 또 만들면 같은 파일을 두 개가
# 열고 subscribe 목록이 갈려서 푸시가 절반만 나간다.
pre = MobileEventStore(Path(_STATE) / "pre.db")
d2 = SimpleNamespace(auth=_auth, app=None, calls=None, state_dir=lambda: route_state,
                     character=lambda: "", registry={"events": pre})
check("★ registry 에 있던 저장소를 그대로 쓴다(두 개가 되면 푸시가 절반만 나간다)",
      register(FastAPI(), d2) is pre)

client = TestClient(api)
H = {"Authorization": "Bearer " + TOKEN}

check("토큰 없이 목록을 못 본다", client.get("/v1/events").status_code == 401)
check("틀린 토큰도 401",
      client.get("/v1/events", headers={"Authorization": "Bearer nope"}).status_code == 401)
check("실패는 {ok:false,error} 로 나간다",
      client.get("/v1/events").json().get("ok") is False)

j1 = store.publish("작업", "NVRAM 파라미터 테이블 diff 완료",
                   sub="851 u16 · 100 f32 대조 — 변경 12건, 타입 불일치 2건",
                   ts="2026-08-19T18:26:00+09:00",
                   acts=[{"label": "결과 열기", "kind": "prim",
                          "action": "job:job_0819_nvram_diff"}])
j2 = store.publish("대화", "먼저 말을 걸었다", ts="2026-08-19T18:40:00+09:00",
                   acts=[{"label": "통화 시작", "kind": "prim", "action": "call:u_1"},
                         {"label": "텍스트로 답", "kind": "", "action": "text"}])

r = client.get("/v1/events", headers=H)
check("목록이 나온다", r.status_code == 200 and r.json()["ok"], r.text)
check("최신 우선", [e["title"] for e in r.json()["events"]][0] == "먼저 말을 걸었다", r.json())
check("미읽음 수가 함께 온다(하단 내비 뱃지가 여기서 파생된다)", r.json()["unread"] == 2, r.json())
check("분류 필터", len(client.get("/v1/events?cat=작업", headers=H).json()["events"]) == 1)
check("모르는 분류는 400(빈 목록으로 얼버무리지 않는다)",
      client.get("/v1/events?cat=알림", headers=H).status_code == 400)
# ⚠ 쿼리스트링에 ts 를 **그대로** 붙이면 '+09:00' 의 '+' 가 공백으로 디코드된다.
# 폰이 반드시 한 번은 이렇게 보내므로, 인코딩한 쪽과 안 한 쪽이 같은 답을 줘야 한다.
raw = client.get("/v1/events?since=" + j1["ts"], headers=H)
enc = client.get("/v1/events", headers=H, params={"since": j1["ts"]})
check("since 가 듣는다", [e["title"] for e in enc.json()["events"]] == ["먼저 말을 걸었다"], enc.text)
check("★ '+' 를 인코딩 안 한 since 도 같은 답을 준다(URL 규칙상 공백으로 도착한다)",
      raw.status_code == 200 and raw.json() == enc.json(), raw.text)
check("망가진 since 는 400", client.get("/v1/events?since=어제", headers=H).status_code == 400)

r = client.get("/v1/events/" + j1["id"], headers=H)
check("하나를 인출한다(FCM 으로 깨어난 뒤 §7.3)",
      r.status_code == 200 and r.json()["event"]["id"] == j1["id"], r.text)
check("없는 id 는 404", client.get("/v1/events/nope", headers=H).status_code == 404)
check("하나 인출도 토큰이 필요하다", client.get("/v1/events/" + j1["id"]).status_code == 401)

r = client.get("/v1/events/state?ids=%s,%s,zzz" % (j1["id"], j2["id"]), headers=H)
check("★ /v1/events/state 가 {id} 에 먹히지 않는다(등록 순서 함정)",
      r.status_code == 200 and r.json()["ok"], r.text)
check("모르는 id 는 gone 으로 답한다", r.json()["gone"] == ["zzz"], r.json())
check("ids 없이 물어도 죽지 않는다",
      client.get("/v1/events/state", headers=H).json() == {"ok": True, "gone": [], "read": []})

r = client.post("/v1/events/%s/read" % j1["id"], headers=H)
check("읽음 처리 뒤 미읽음이 준다", r.status_code == 200 and r.json()["unread"] == 1, r.text)
check("읽은 것은 state 의 read 로 나온다",
      client.get("/v1/events/state?ids=" + j1["id"], headers=H).json()["read"] == [j1["id"]])
check("없는 것을 읽음 처리하면 404(폰은 그걸 보고 알림을 지운다)",
      client.post("/v1/events/nope/read", headers=H).status_code == 404)

r = client.post("/v1/events/read-all", headers=H)
check("모두 읽음", r.status_code == 200 and r.json()["unread"] == 0, r.text)
check("read-all 이 {id}/read 에 먹히지 않는다", "no such event" not in r.text)

r = client.post("/v1/events/%s/dismiss" % j2["id"], headers=H)
check("정리하면 목록에서 사라진다",
      r.status_code == 200 and len(client.get("/v1/events", headers=H).json()["events"]) == 1, r.text)
check("정리된 것은 state 의 gone 으로 나온다(resume 동기화)",
      client.get("/v1/events/state?ids=" + j2["id"], headers=H).json()["gone"] == [j2["id"]])
check("정리도 토큰이 필요하다", client.post("/v1/events/%s/dismiss" % j1["id"]).status_code == 401)

body = json.dumps(client.get("/v1/events", headers=H).json(), ensure_ascii=False)
check("★ 응답에 설정·API 키가 실리지 않는다", "api_key" not in body and "sk-" not in body, body[:120])


print("\n[9] 규약 — 이 파일이 스스로 지키는 것들")

src = open("main/mobile/mobile_events.py", encoding="utf-8").read()
check("FastAPI 타입을 모듈 최상단에서 가져온다(안 그러면 전 엔드포인트 422)",
      "from fastapi import HTTPException, Request" in src)
check("register(api, deps) 계약을 노출한다", "def register(api, deps):" in src)
check("state 라우트가 {event_id} 보다 먼저 등록된다",
      src.index('@api.get("/v1/events/state")') < src.index('@api.get("/v1/events/{event_id}")'))
check("read-all 이 {event_id}/read 보다 먼저 등록된다",
      src.index('@api.post("/v1/events/read-all")') < src.index('@api.post("/v1/events/{event_id}/read")'))
check("모든 엔드포인트가 첫 줄에서 인증한다",
      src.count("deps.auth(request)") == src.count("def events_"), src.count("deps.auth(request)"))

print("\n[10] 회귀 — 조용히 새던 자리들 (검토에서 잡아 고친 것들)")

from main.mobile.mobile_events import _parse_ts

# ① 못 읽는 시각이 500 이 되던 자리.
#    ⚠ Windows 에서 `datetime(1970,1,1).astimezone()` 은 ValueError 가 아니라
#    **OSError(EINVAL)** 를 던진다. ValueError 만 잡던 라우트가 그대로 뚫렸다.
try:
    _parse_ts("1969-12-31T23:59:59")
    leaked = ""
except ValueError:
    leaked = ""                              # 400 으로 거절해도 계약은 지킨 것이다
except OSError as e:
    leaked = repr(e)
check("★ 오프셋 없는 1970 이전 시각이 OSError 로 새지 않는다(ValueError 만 잡던 라우트가 500 을 낸다)",
      not leaked, leaked)

loose = TestClient(api, raise_server_exceptions=False)   # 500 을 예외로 안 바꿔야 보인다
r = loose.get("/v1/events?since=1970-01-01T00:00:00", headers=H)
check("★ 못 읽는 since 로 500 이 새지 않는다(400 이거나 그냥 답한다)",
      r.status_code in (200, 400), (r.status_code, r.text[:80]))

# ② 증분 커서가 '이벤트 시각'이면 과거 시각을 달고 뒤늦게 들어온 이벤트가 영영 빠진다.
#    §7.2 의 일정(예정 시각이 과거) · 한참 뒤에 끝난 작업 · NTP 되감김이 전부 여기다.
stc = fresh("cursor.db")
now = datetime.now().astimezone()
first = stc.publish("작업", "지금 것", ts=now.isoformat())
_, cur0, _ = stc.page()
late = stc.publish("일정", "뒤늦게 온 과거건", ts=(now - timedelta(hours=3)).isoformat())
by_time = [e["title"] for e in stc.list(since=first["ts"])]
by_cursor = [e["title"] for e in stc.page(cursor=cur0)[0]]
check("★ 과거 시각으로 발행해도 커서 인출에는 걸린다(시각 커서는 이걸 영영 놓쳤다)",
      by_cursor == ["뒤늦게 온 과거건"], (by_time, by_cursor))

drain, cur, more = [], 0, True
while more:
    part, cur, more = stc.page(cursor=cur, limit=1)   # 한 건씩 — 잘려도 빈틈이 없어야 한다
    drain += [x["title"] for x in part]
check("★ 커서 드레인에 빈틈이 없다(more 가 참이면 곧바로 한 번 더 물어라)",
      drain == ["지금 것", "뒤늦게 온 과거건"], drain)
check("빈 응답은 커서를 되돌리지 않는다(뒤로 가면 이미 받은 걸 또 받거나 새 걸 건너뛴다)",
      stc.page(cursor=cur)[1] == cur, (cur, stc.page(cursor=cur)[1]))

env = client.get("/v1/events", headers=H).json()
check("응답 봉투에 cursor 와 more 가 실린다", isinstance(env.get("cursor"), int) and "more" in env, env)
late2 = store.publish("일정", "폰이 자는 새 들어온 과거건", ts="2026-08-18T09:00:00+09:00")
got = client.get("/v1/events", headers=H, params={"cursor": env["cursor"]}).json()
check("★ 폰이 cursor 로 물으면 과거 시각 이벤트도 받는다(설계서에 없던 것은 추가만 했다)",
      [e["id"] for e in got["events"]] == [late2["id"]], got)
check("§7.2 레코드 모양은 그대로다(cursor 는 레코드가 아니라 봉투에 있다)",
      "cursor" not in got["events"][0], got["events"][0])
check("숫자만 준 since 는 커서로 넘겨짚지 않는다(epoch 초를 커서로 읽으면 영원히 빈 목록이다)",
      client.get("/v1/events?since=1755600000", headers=H).status_code == 400)
check("cursor 와 cat 은 겹칠 수 없다(분류마다 커서가 갈리면 이벤트가 샌다)",
      client.get("/v1/events?cursor=0&cat=작업", headers=H).status_code == 400)

# ③ 상한에 걸린 상태에서 과거 ts 를 발행하면 _trim 이 방금 넣은 행을 그 자리에서 지운다.
#    그런데도 성공을 돌려주고 구독자(=FCM)까지 깨우면, 폰은 웨이크를 받고 인출할 때 404 다.
stt = fresh("trimnotify.db", max_events=3)
woke = []
stt.subscribe(lambda rec: woke.append(rec["id"]))
for i in range(3):
    stt.publish("작업", "n%d" % i, ts=(base + timedelta(minutes=i)).isoformat())
woke[:] = []
check("★ 저장되자마자 정리될 과거 이벤트는 성공이 아니다(폰이 웨이크를 받고 404 를 본다)",
      refuses(stt.publish, "작업", "아주 옛것", None, None, "2020-01-01T00:00:00+09:00"))
check("★ 지워졌으면 구독자(=FCM)도 안 깨운다", woke == [], woke)
check("상한에 안 걸리는 발행은 그대로 성공한다",
      stt.publish("작업", "새것", ts=(base + timedelta(minutes=9)).isoformat())["title"] == "새것"
      and stt.count() == 3, stt.count())

# ④ 라우트가 `async def` 면 안에서 잡는 동기 SQLite 락이 **이벤트 루프**를 잡는다.
#    그동안 같은 앱의 /v1/health · 통화 라우트까지 함께 선다.
check("★ 라우트가 동기 def 다(FastAPI 가 스레드풀에서 돌린다)",
      "async def events_" not in src, "async def events_ 가 남아 있다")
try:
    import asyncio
    import time as _time

    import httpx                              # TestClient 가 이미 쓰는 물건이다

    probe = FastAPI()
    pstore = register(probe, SimpleNamespace(auth=_auth, app=None, calls=None,
                                             state_dir=lambda: route_state,
                                             character=lambda: "", registry={}))

    @probe.get("/v1/health")
    async def _probe_health():                # 게이트웨이의 이웃 라우트를 흉내낸다
        return {"ok": True}

    def _hold():
        # 본체 스레드가 발행 중인 상황 — 저장소 락은 이렇게 잡혀 있다.
        with pstore._lock:
            _time.sleep(0.6)

    async def _race():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=probe),
                                     base_url="http://probe") as c:
            threading.Thread(target=_hold, daemon=True).start()
            _time.sleep(0.05)
            t0 = _time.perf_counter()

            async def hit(call):
                await call()
                return _time.perf_counter() - t0

            return await asyncio.gather(
                hit(lambda: c.post("/v1/events/read-all", headers=H)),
                hit(lambda: c.get("/v1/health")))

    slow, fast = asyncio.run(_race())
    check("★ 저장소 락을 기다리는 동안 같은 앱의 다른 라우트는 안 선다",
          fast < 0.3 <= slow, ("events %.2fs" % slow, "health %.2fs" % fast))
except ImportError as e:
    print("  OK   httpx 가 없어 동시성 검사는 건너뛴다 | %s" % e)

# ⑤ `dict(rec)` 는 얕은 복사라 acts 리스트가 원본과 같은 물건이었다.
stm = fresh("mutate.db")
stm.subscribe(lambda rec: rec.get("acts", []).append({"label": "오염", "kind": "", "action": "text"}))
second = []
stm.subscribe(lambda rec: second.append(len(rec.get("acts", []))))
rm = stm.publish("작업", "버튼 하나", acts=[{"label": "결과 열기", "kind": "prim", "action": "job:A"}])
check("★ 구독자 사본은 깊은 복사다(얕으면 첫 구독자가 반환값과 다음 구독자를 함께 오염시킨다)",
      second == [1] and len(rm["acts"]) == 1, (second, rm["acts"]))

# ⑦ registry 저장 실패는 **모든 푸시가 영영 안 나가는** 고장인데 단서가 없었다.
_logs = []


class _Cap(logging.Handler):
    def emit(self, r):
        _logs.append(r)


class _DeafRegistry(dict):
    def get(self, k, d=None):
        return None

    def __setitem__(self, k, v):
        raise RuntimeError("registry 가 잠겼다")


_h = _Cap()
logging.getLogger("main.mobile.mobile_events").addHandler(_h)
logging.disable(logging.NOTSET)               # 이 파일은 맨 위에서 로그를 껐다
register(FastAPI(), SimpleNamespace(auth=_auth, app=None, calls=None,
                                    state_dir=lambda: route_state,
                                    character=lambda: "", registry=_DeafRegistry()))
logging.disable(logging.CRITICAL)
logging.getLogger("main.mobile.mobile_events").removeHandler(_h)
check("★ registry 저장 실패를 로그 없이 삼키지 않는다(푸시가 영영 안 나가는데 단서가 없었다)",
      any(r.levelno >= logging.ERROR for r in _logs), [r.getMessage()[:40] for r in _logs])

# ⑧ FastAPI 의 타입 검증(422)은 `deps.auth` **앞**에서 나간다 — 토큰 없이 파라미터
#    이름·타입을 알아낼 수 있고, 오류 모양도 이 게이트웨이의 것이 아니다.
r = client.get("/v1/events?limit=abc")
check("★ 타입 틀린 쿼리도 인증이 먼저다(토큰 없이 파라미터 이름·타입을 알아낼 수 없다)",
      r.status_code == 401 and r.json().get("ok") is False, (r.status_code, r.text[:80]))
r = client.get("/v1/events?limit=abc", headers=H)
check("틀린 limit 은 {ok:false,error} 로 답한다({detail:[...]} 가 아니라)",
      r.status_code == 400 and r.json().get("ok") is False and "detail" not in r.json(), r.text)

# ⑨ v9 는 `e.acts ? ... : ''` 라 **빈 배열이 truthy** 다 — [] 를 실으면 카드마다
#    버튼 없는 빈 줄이 붙는다(§7.2 예시와 v9 의 일정 이벤트에는 acts 키가 아예 없다).
plain = store.publish("일정", "acts 없는 일정")
check("★ acts 가 비면 키를 아예 뺀다(빈 배열은 v9 에서 빈 버튼 줄이 된다)", "acts" not in plain, plain)
check("acts 가 있으면 그대로 실린다", j1.get("acts"), j1)
fetched = client.get("/v1/events/" + plain["id"], headers=H).json()["event"]
check("DB 에서 읽어도 같은 모양이다(발행 직후와 인출이 갈리면 폰이 두 모양을 본다)",
      "acts" not in fetched, fetched)

# ⑩ 서버는 계약대로 `call:<utteranceId>` 를 요구하지만 v9 는 `a===\'call\'` 완전일치라
#    어느 분기에도 안 걸린다. 서버를 v9 에 맞추면 설계서가 지므로, 앱이 고칠 수 있게
#    파일에 적어 둔다.
check("★ v9 의 `call` 완전일치 불일치를 파일에 적어 뒀다(앱이 접두사 분기를 해야 한다)",
      "mivis_mobile_v9.html:910" in src and "startsWith(\'call:\')" in src)


print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
