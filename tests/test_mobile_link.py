# -*- coding: utf-8 -*-
"""링크 상태(F-1, §6.1) — 폰이 '어떤 길로 닿아 있나'를 묻는 자리.

이 층에서 조용히 잘못될 수 있는 것들:
  ① Tailscale 이 없는데 direct 로 답하는 것. 폰은 "직결 7ms"를 띄우고, 사용자는 밖에서
     전화가 안 될 때 원인을 못 찾는다. 이 파일의 ★ 항목 대부분이 이걸 본다.
  ② USB 터널·LAN 으로 들어온 연결을 직결이라 부르는 것. 그 길은 집 밖에 없다.
  ③ DERP 로 잰 63ms 를 '직결 63ms' 로 붙이는 것. 수치가 붙으면 더 그럴듯한 거짓말이 된다.
  ④ 홉1·2 를 서버가 bad 로 단정하는 것. 폰은 자기 터널이 끊긴 줄 알고 엉뚱한 데를 고친다.
  ⑤ ping(초 단위)을 요청이 기다리는 것. 2초마다 오는 pill 하나가 게이트웨이를 막는다.
"""
import io
import json
import logging
import sys
import time
import inspect
import tempfile
from types import SimpleNamespace
from pathlib import Path

sys.path.insert(0, ".")

import os
os.environ.setdefault("MIVIS_STATE_DIR", tempfile.mkdtemp(prefix="mivis-linktest-"))

from main.mobile import mobile_link
from main.mobile.mobile_link import LinkStore, register, _parse_ping, _parse_status

logging.disable(logging.CRITICAL)
ok = True

TOKEN = "t" * 40


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


def wait_for(fn, timeout=4.0):
    """백그라운드 스레드를 기다린다(고정 sleep 은 느리거나 불안정하다)."""
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.01)
    return False


# ─── 대역 ────────────────────────────────────────────────────────────────────
class FakeApp:
    def __init__(self, llm=True, tts=True, cfg=None):
        self.config = {"mobile": dict(cfg or {})}
        self.llm_client = object() if llm else None
        self.voice_synthesis = object() if tts else None
        self.tts_enabled = tts


def mk(exec_fn=None, cfg=None, llm=True, tts=True):
    """게이트웨이 없이 store 하나. 밖으로 나가는 구멍(_exec)만 갈아 끼운다."""
    app = FakeApp(llm=llm, tts=tts, cfg=cfg)
    deps = SimpleNamespace(
        app=app,
        auth=lambda request: None,
        calls=None,
        state_dir=lambda: Path(os.environ["MIVIS_STATE_DIR"]),
        character=lambda: "ELAINA",
        registry={},
    )
    store = LinkStore(deps)
    if exec_fn is not None:
        store._exec = exec_fn
    return store


def phone(name="galaxy-s24", ip="100.90.2.2", cur="", relay="tok", online=True, os_="android"):
    return {"HostName": name, "DNSName": name + ".tail1234.ts.net.", "OS": os_,
            "Online": online, "Active": True, "CurAddr": cur, "Relay": relay,
            "TailscaleIPs": [ip]}


def status_json(backend="Running", peers=(), host="NangManCat-PC"):
    return json.dumps({
        "BackendState": backend,
        "Self": {"HostName": host, "DNSName": host.lower() + ".tail1234.ts.net.",
                 "Online": True, "TailscaleIPs": ["100.90.1.1"]},
        "Peer": {("key%d" % i): p for i, p in enumerate(peers)},
    })


def fake_exec(status_out="", ping_out="", err="", ping_delay=0.0, log=None):
    def _f(args, timeout):
        if log is not None:
            log.append(tuple(args))
        if args and args[0] == "status":
            return status_out, err
        if ping_delay:
            time.sleep(ping_delay)
        return ping_out, ""
    return _f


PONG_DIRECT = "pong from galaxy-s24 (100.90.2.2) via 192.168.0.5:41641 in 7ms"
PONG_DERP = "pong from galaxy-s24 (100.90.2.2) via DERP(tok) in 63ms"
PHONE_IP = "100.90.2.2"


print("\n[1] Tailscale 이 없을 때 — 없다고 말하는가")

store = mk(cfg={"tailscale_exe": r"C:\없는곳\tailscale.exe"})
check("실행 파일을 못 찾으면 빈 문자열(설정 경로만 본다)", store.exe() == "", store.exe())
r = store.link(PHONE_IP)
check("응답 자체는 성공한다(못 알아낸 것이지 고장난 게 아니다)", r["ok"] is True, r)
check("★ 없으면 unknown 이다 — direct 로 위장하지 않는다", r["state"] == "unknown", r)
check("왜 모르는지 말한다", r["reason"] == "tailscale-missing", r)
check("★ 지어낸 RTT 를 붙이지 않는다", r["rtt_ms"] is None, r)
check("피어도 모른다고 답한다", r["peer"] is None and r["via"] is None, r)
check("호스트명은 그래도 알려준다(폰이 어느 PC 인지 적게)", bool(r["host"]), r)
check("checked_at 이 있다(캐시를 캐시라고 말하는 값)", bool(r["checked_at"]), r)
check("계약된 키가 다 있다",
      set(r) == {"ok", "state", "reason", "rtt_ms", "host", "peer", "via", "checked_at"}, set(r))


print("\n[2] 설치는 됐지만 못 쓰는 상태 — 구분해서 말하는가")

for backend, want in (("NeedsLogin", "logged-out"), ("NoState", "logged-out"),
                      ("NeedsMachineAuth", "logged-out"), ("Stopped", "stopped"),
                      ("Starting", "starting")):
    s = mk(fake_exec(status_json(backend=backend, peers=[phone(cur="1.2.3.4:41641")])))
    r = s.link(PHONE_IP)
    check("%s → reason=%s" % (backend, want), r["reason"] == want, r)
    check("★ %s 인데 direct 라고 하지 않는다" % backend, r["state"] == "unknown", r)

s = mk(fake_exec("", err="timeout"))
check("status 가 시간 초과면 그렇다고 말한다", s.link(PHONE_IP)["reason"] == "status-timeout")
s = mk(fake_exec("이건 JSON 이 아니다"))
r = s.link(PHONE_IP)
check("출력이 깨져도 죽지 않고 unknown 을 준다",
      r["state"] == "unknown" and r["reason"] == "status-failed", r)


print("\n[3] status 파싱 — 직결과 릴레이를 가르는가")

snap = _parse_status(status_json(peers=[phone(cur="1.2.3.4:41641", relay="tok")]))
check("정상이면 reason 이 비어 있다", snap["reason"] == "", snap["reason"])
check("PC 이름을 읽는다", snap["host"] == "NangManCat-PC", snap["host"])
check("★ CurAddr 이 있으면 직결이다(Relay 가 같이 있어도 — 홈 DERP 는 늘 적혀 있다)",
      snap["peers"][0]["cur_addr"] and snap["peers"][0]["relay"], snap["peers"][0])

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:41641")]), ping_out=""))
r = s.link(PHONE_IP)
check("CurAddr 만 보고도 직결이라 답한다", r["state"] == "direct", r)
check("아직 안 잰 RTT 는 null 이고 그렇다고 말한다",
      r["rtt_ms"] is None and r["reason"] == "rtt-pending", r)
check("피어 이름을 알려준다", r["peer"] == "galaxy-s24", r)

s = mk(fake_exec(status_json(peers=[phone(cur="", relay="tok")]), ping_out=""))
r = s.link(PHONE_IP)
check("CurAddr 이 없고 Relay 만 있으면 릴레이다", r["state"] == "relay", r)
check("어느 DERP 인지 적는다", r["via"] == "DERP tok", r)

s = mk(fake_exec(status_json(peers=[phone(cur="", relay="")]), ping_out=""))
r = s.link(PHONE_IP)
check("★ 둘 다 비면 '경로 없음'이 아니라 '아직 모름'이다(트래픽 없으면 협상도 없다)",
      r["state"] == "unknown" and r["reason"] == "path-idle", r)

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:41641", online=False)])),
       cfg={"peer": "galaxy-s24"})
check("설정으로 고른 피어가 오프라인이면 down 이다",
      s.link("")["state"] == "down", s.link(""))
s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:41641", online=False)]), ping_out=""))
check("★ 지금 말을 걸어오는 피어는 표가 offline 이라 해도 down 이 아니다(연결이 증거다)",
      s.link(PHONE_IP)["state"] == "direct", s.link(PHONE_IP))


print("\n[4] ping 파싱 — 경로와 수치를 함께 읽는가")

p = _parse_ping(PONG_DIRECT)
check("직결 pong 을 읽는다", p["path"] == "direct" and p["rtt_ms"] == 7, p)
p = _parse_ping(PONG_DERP)
check("DERP pong 을 읽는다", p["path"] == "relay" and p["rtt_ms"] == 63, p)
check("어느 DERP 인지 남긴다", p["via"] == "DERP tok", p)
check("소수점 ms 는 반올림한다", _parse_ping("pong from x (100.1.1.1) via 1.2.3.4:1 in 7.4ms")["rtt_ms"] == 7)
p = _parse_ping("no matching peer")
check("실패 출력에서는 아무것도 읽지 않는다", p["path"] is None and p["rtt_ms"] is None, p)
p = _parse_ping("pong from x (100.1.1.1) in 9ms")
check("★ 경로를 모르면 잰 수치도 버린다(경로 없는 ms 는 붙일 곳이 없다)",
      p["path"] is None and p["rtt_ms"] is None, p)


print("\n[5] 피어 찾기 — 이 요청이 누구인가")

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:41641")]), ping_out=PONG_DIRECT))
r = s.link("127.0.0.1")
check("★ tailnet 밖에서 들어온 요청은 직결이 아니다(USB 터널·adb reverse·LAN)",
      r["state"] == "unknown" and r["reason"] == "not-tailnet-client", r)
check("그때는 피어도 이름 붙이지 않는다", r["peer"] is None, r)
check("사설 LAN 주소도 마찬가지", mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")])),
                              ).link("192.168.0.7")["reason"] == "not-tailnet-client")

s = mk(fake_exec(status_json(peers=[phone(ip="100.90.9.9", cur="1.2.3.4:1")]), ping_out=""))
r = s.link(PHONE_IP)
check("tailnet 주소인데 아는 피어가 아니면 모른다고 한다",
      r["state"] == "unknown" and r["reason"] == "peer-unknown", r)

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")]), ping_out=""))
r = s.link("")            # 내부 호출 — 요청 주소를 볼 수 없다
check("주소를 못 볼 땐 추정으로 고르되 추정이라고 말한다",
      r["state"] == "direct" and r["reason"] == "peer-guessed", r)

s = mk(fake_exec(status_json(peers=[phone(name="a", ip="100.1.1.1", cur="1.2.3.4:1"),
                                    phone(name="b", ip="100.1.1.2", cur="1.2.3.4:1")]),
                 ping_out=""))
check("후보가 여럿이면 찍지 않는다", s.link("")["reason"] == "peer-unknown", s.link(""))

s = mk(fake_exec(status_json(peers=[phone(name="a", ip="100.1.1.1", cur="1.2.3.4:1"),
                                    phone(name="b", ip="100.1.1.2", cur="1.2.3.4:1")]),
                 ping_out=""), cfg={"peer": "b"})
check("설정에 이름이 있으면 그걸 쓴다", s.link("")["peer"] == "b", s.link(""))


print("\n[6] RTT — 잰 경로와만 짝지어 나가는가")

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:41641")]), ping_out=PONG_DIRECT))
r = s.link(PHONE_IP)
check("첫 답은 RTT 없이 나온다(ping 을 기다리지 않는다)", r["rtt_ms"] is None, r)
check("ping 이 백그라운드로 돌았다", wait_for(lambda: bool(s._ping)))
r = s.link(PHONE_IP)
check("다음 답부터 RTT 가 실린다", r["rtt_ms"] == 7 and r["state"] == "direct", r)

# 표는 직결이라는데 실제 패킷은 DERP 를 탔다 → 측정이 이긴다
s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:41641")]), ping_out=PONG_DERP))
s.link(PHONE_IP)
wait_for(lambda: bool(s._ping))
r = s.link(PHONE_IP)
check("★ DERP 로 잰 63ms 를 '직결 63ms' 로 붙이지 않는다(측정이 표를 이긴다)",
      r["state"] == "relay" and r["rtt_ms"] == 63 and r["via"] == "DERP tok", r)


print("\n[7] 성능 — pill 하나가 게이트웨이를 막지 않는가")

log = []
s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")]), ping_out=PONG_DIRECT,
                 ping_delay=1.2, log=log))
t0 = time.time()
r = s.link(PHONE_IP)
first = time.time() - t0
check("★ ping 이 1.2초 걸려도 요청은 즉시 답한다", first < 0.5, "%.2fs" % first)
t0 = time.time()
for _ in range(5):
    s.link(PHONE_IP)
check("★ 2초 폴링 5번이 CLI 를 다시 부르지 않는다(status 캐시)",
      sum(1 for a in log if a[0] == "status") == 1, log)
check("ping 도 겹쳐 돌지 않는다", sum(1 for a in log if a[0] == "ping") == 1, log)
check("반복 호출도 안 느리다", (time.time() - t0) < 0.5, "%.2fs" % (time.time() - t0))

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")]), ping_out=PONG_DIRECT, log=log),
       cfg={"link_cache_sec": 0.05})
s.link(PHONE_IP)
before = len([a for a in log if a[0] == "status"])
time.sleep(0.08)
s.link(PHONE_IP)
check("캐시가 만료되면 다시 조회한다(멈춘 값이 굳지 않게)",
      wait_for(lambda: len([a for a in log if a[0] == "status"]) > before))
a1 = s.link(PHONE_IP)["checked_at"]
check("checked_at 이 수집 시각이다(요청 시각이 아니다)", bool(a1), a1)

check("낡은 값을 돌려주더라도 기다리지 않는다(첫 채움만 상한을 두고 기다린다)",
      mobile_link.FIRST_FILL_WAIT_SEC <= 2.0, mobile_link.FIRST_FILL_WAIT_SEC)
check("ping 캐시가 status 캐시보다 훨씬 길다(초 단위 명령이다)",
      mobile_link.PING_TTL_SEC >= 3 * mobile_link.STATUS_TTL_SEC,
      (mobile_link.PING_TTL_SEC, mobile_link.STATUS_TTL_SEC))


print("\n[8] 프리플라이트 — 아는 만큼만 말하는가")

s = mk(cfg={"tailscale_exe": r"C:\없는곳\tailscale.exe"})
pf = s.preflight(PHONE_IP)
check("홉이 셋이다", [h["n"] for h in pf["hops"]] == [1, 2, 3], pf)
check("이름이 설계서와 같다", [h["name"] for h in pf["hops"]] == ["터널", "경로", "MIVIS"], pf)
check("★ 모르는 홉1·2 를 bad 로 단정하지 않는다(폰이 자기 판정을 쓰게 둔다)",
      pf["hops"][0]["state"] == "unknown" and pf["hops"][1]["state"] == "unknown", pf)
check("모른다는 사실을 사람 말로도 적는다", "Tailscale" in pf["hops"][0]["detail"], pf["hops"][0])
check("홉3 은 서버만 아는 것이라 판정한다", pf["hops"][2]["state"] == "ok", pf["hops"][2])

s = mk(fake_exec(status_json(backend="Stopped", peers=[phone()])))
pf = s.preflight(PHONE_IP)
check("PC 쪽이 확실히 꺼졌으면 warn 으로 말한다(bad 는 폰 터널을 가리킨다)",
      pf["hops"][0]["state"] == "warn" and "PC" in pf["hops"][0]["detail"], pf["hops"][0])

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")]), ping_out=PONG_DIRECT))
s.preflight(PHONE_IP)
wait_for(lambda: bool(s._ping))
pf = s.preflight(PHONE_IP)
check("직결이면 홉1·2 가 ok", [h["state"] for h in pf["hops"][:2]] == ["ok", "ok"], pf)
check("경로 칸에 수치를 함께 적는다", "7ms" in pf["hops"][1]["detail"], pf["hops"][1])

s = mk(fake_exec(status_json(peers=[phone(cur="", relay="tok")]), ping_out=PONG_DERP))
s.preflight(PHONE_IP)
wait_for(lambda: bool(s._ping))
pf = s.preflight(PHONE_IP)
check("릴레이는 warn 이다(정상이지만 지연이 는다 — §6.1)",
      pf["hops"][1]["state"] == "warn" and "DERP" in pf["hops"][1]["detail"], pf["hops"][1])

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")])), llm=False)
pf = s.preflight(PHONE_IP)
check("LLM 이 없으면 홉3 이 bad", pf["hops"][2]["state"] == "bad", pf["hops"][2])
check("★ '무응답' 이라고 적지 않는다(이 응답 자체가 서비스가 살아 있다는 증거다)",
      "무응답" not in pf["hops"][2]["detail"], pf["hops"][2])

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")])), tts=False)
pf = s.preflight(PHONE_IP)
check("TTS 만 없으면 warn(통화는 되고 목소리가 없다)",
      pf["hops"][2]["state"] == "warn" and "음성" in pf["hops"][2]["detail"], pf["hops"][2])

s = mk(fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")]), ping_out=PONG_DIRECT))
wait_for(lambda: True, 0)
check("★ link 와 preflight 가 서로 다른 말을 하지 않는다",
      s.preflight(PHONE_IP)["hops"][1]["detail"].startswith("직결")
      and s.link(PHONE_IP)["state"] == "direct")


print("\n[9] 모듈 계약 — 게이트웨이가 배선할 수 있는가")

try:
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    HAVE_FASTAPI = True
except Exception as e:                       # noqa: BLE001
    HAVE_FASTAPI = False
    print("  --   FastAPI 없음 — 라우트 검사를 건너뛴다 (%s)" % e)

if HAVE_FASTAPI:
    api = FastAPI()
    app = FakeApp()

    def auth(request):
        got = request.headers.get("authorization") or ""
        if got != "Bearer " + TOKEN:
            raise HTTPException(status_code=401, detail="unauthorized")

    deps = SimpleNamespace(app=app, auth=auth, calls=None,
                           state_dir=lambda: Path(os.environ["MIVIS_STATE_DIR"]),
                           character=lambda: "ELAINA", registry={})
    store = register(api, deps)
    # register 는 부팅을 위해 미리 한 번 조회한다 — 그 스레드가 끝난 뒤에 대역을 물려야
    # 늦게 도착한 진짜 결과가 대역을 덮어쓰지 않는다.
    check("register 가 미리 한 번 데워 둔다(첫 프리플라이트가 안 기다리게)",
          wait_for(lambda: store._snap is not None))
    store._exec = fake_exec(status_json(peers=[phone(cur="1.2.3.4:1")]), ping_out=PONG_DIRECT)
    with store._lock:
        store._snap = None
    store._first.clear()

    check("register 가 store 를 돌려준다", isinstance(store, LinkStore))
    check("registry 에 자기 것을 넣는다", deps.registry.get("link") is store, deps.registry)

    paths = {r.path for r in api.routes}
    check("설계서와 같은 경로에 붙는다", {"/v1/link", "/v1/preflight"} <= paths, paths)

    for r in api.routes:
        if r.path in ("/v1/link", "/v1/preflight"):
            check("★ %s 는 async 가 아니다(첫 조회 대기가 이벤트 루프를 막으면 안 된다)"
                  % r.path, not inspect.iscoroutinefunction(r.endpoint))

    client = TestClient(api)
    check("토큰 없이 들어오면 401", client.get("/v1/link").status_code == 401)
    check("preflight 도 잠겨 있다", client.get("/v1/preflight").status_code == 401)

    H = {"Authorization": "Bearer " + TOKEN}
    res = client.get("/v1/link", headers=H)
    check("★ 토큰이 맞으면 200 이다(422 면 Request 애노테이션이 안 풀린 것)",
          res.status_code == 200, res.text)
    body = res.json()
    check("계약된 키가 다 온다",
          set(body) == {"ok", "state", "reason", "rtt_ms", "host", "peer", "via", "checked_at"},
          body)
    check("TestClient 는 tailnet 밖이라 직결이라 하지 않는다",
          body["state"] == "unknown" and body["reason"] == "not-tailnet-client", body)

    res = client.get("/v1/preflight", headers=H)
    check("preflight 도 200", res.status_code == 200, res.text)
    check("홉 셋이 온다", len(res.json()["hops"]) == 3, res.json())
    check("★ 응답에 설정·토큰이 실리지 않는다",
          "token" not in res.text and TOKEN not in res.text, res.text[:200])


print("\n[10] 코드 규약 — 다음 사람이 같은 함정을 안 밟게")

src = io.open("main/mobile/mobile_link.py", encoding="utf-8").read()
head = src.split("logger = logging.getLogger")[0]
check("★ FastAPI Request 를 모듈 최상단에서 가져온다(함수 안 import 는 전부 422 로 죽는다)",
      "from fastapi import Request" in head, )
check("그 이유가 주석에 남아 있다", "422" in head)
check("★ subprocess 에 timeout 이 있다(없으면 스레드가 영영 안 돌아온다)",
      "timeout=timeout" in src)
check("★ Windows 콘솔 창이 뜨지 않는다", "CREATE_NO_WINDOW" in src)
check("ping 은 자체 상한도 준다", '"--timeout", "3s"' in src)
check("X-Forwarded-For 를 믿지 않는다(헤더로 tailnet 노드 위장 가능)",
      "X-Forwarded-For" in src and "request.client" in src)
check("모듈 독스트링이 왜 있는지를 설명한다",
      (mobile_link.__doc__ or "").count("\n") > 20)
check("reason 어휘가 문서로 남아 있다",
      all(k in (mobile_link.__doc__ or "")
          for k in ("tailscale-missing", "logged-out", "not-tailnet-client")))

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
