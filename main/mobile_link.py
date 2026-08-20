# -*- coding: utf-8 -*-
"""링크 상태 — 폰이 "지금 PC 까지 **어떤 길로** 닿아 있나"를 묻는 곳.

부팅 프리플라이트 홉2(경로 협상)와 상단 pill 의 `직결 7ms / DERP 63ms / 오프라인`이
전부 여기 답을 읽는다. 즉 이 모듈이 거짓말을 하면 폰이 **엉뚱한 실패 지점**을 그린다.

무엇을 나누고 무엇을 합쳤는가
-----------------------------
    판정        → 한 곳(LinkStore)으로 합쳤다. `/v1/link` 와 `/v1/preflight` 가 각자
                  판정하면 pill 은 직결인데 프리플라이트는 unknown 인 모순이 난다.
                  preflight 는 link() 를 **다시 부르지 않고 그 결과를 재해석**만 한다.
    수집        → 둘로 나눴다. `status`(수십 ms, 5초 캐시) 와 `ping`(초 단위, 15초 캐시).
                  pill 은 2초마다 물어본다 — 요청이 ping 을 기다리면 pill 하나가
                  게이트웨이를 막는다. ping 은 **언제나 백그라운드**다.

무엇을 알아낼 수 없는지가 이 파일의 본론이다
--------------------------------------------
이 PC 에는 Tailscale 이 깔려 있지 않을 수 있다(작성 시점 실제로 없다). 그때 `direct` 로
위장하면 사용자는 "직결 7ms" 를 보고 안심하다가, 밖에서 전화가 안 될 때 원인을 못 찾는다.
그래서 모르면 `unknown` + **왜 모르는지**(reason)를 준다. 설계서 §1.2 '상태 정직성'.

같은 이유로 세 가지를 금지한다:
  ① 요청이 tailnet 주소(100.64/10)에서 오지 않았으면 `direct` 라고 하지 않는다.
     USB 터널·adb reverse·LAN 으로 들어온 연결을 직결이라 부르면 밖에서 그 길은 없다.
  ② RTT 는 **그 RTT 를 잰 경로와만** 짝지어 내보낸다. DERP 로 잰 63ms 를 '직결 63ms'
     로 붙이면 수치가 있어서 더 그럴듯한 거짓말이 된다.
  ③ 홉1·2 는 폰도 자기 쪽에서 판정할 수 있다. 서버가 모르면 `unknown` 을 줘서 폰이
     자기 판정을 쓰게 둔다. PC 쪽이 확실히 꺼져 있을 때만 `warn` 으로 그 사실을 말한다
     (`bad` 로 단정하면 폰은 **자기** 터널이 끊긴 줄 안다).

reason 어휘(폰이 분기에 쓰는 기계용 토큰)
    ""                   설명할 것 없음(정상)
    "probing"            첫 조회가 아직 안 끝났다
    "tailscale-missing"  CLI 를 못 찾았다
    "logged-out"         설치돼 있지만 로그인 안 됨
    "stopped"            로그인은 됐지만 꺼져 있음
    "starting"           올라오는 중
    "backend-unknown"    처음 보는 BackendState
    "status-timeout"     status 가 제한 시간 안에 안 끝났다
    "status-failed"      status 실행/파싱 실패
    "not-tailnet-client" 요청이 tailnet 밖에서 들어왔다(USB 터널·LAN·로컬)
    "peer-unknown"       tailnet 은 떴는데 이 폰이 어느 노드인지 모른다
    "peer-guessed"       피어를 추정으로 골랐다(요청 주소를 못 봤다)
    "peer-offline"       그 피어가 오프라인이다
    "path-idle"          경로가 아직 안 붙었다(트래픽이 없으면 협상도 없다)
    "rtt-pending"        경로는 알지만 RTT 는 아직 안 쟀다
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime
from ipaddress import ip_address, ip_network
from typing import Any, Dict, List, Optional, Tuple

# ⚠ 모듈 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 해석한다.
# 함수 안에서 import 하면 `Request` 를 못 찾아 모든 엔드포인트가 422 로 죽는다(실측).
from fastapi import Request

logger = logging.getLogger(__name__)

# ─── 시간 상수 ───────────────────────────────────────────────────────────────
STATUS_TTL_SEC = 5.0          # pill 이 2초마다 물어도 CLI 는 5초에 한 번만 돈다
PING_TTL_SEC = 15.0           # ping 은 초 단위다 — 이보다 자주 돌 이유가 없다
STATUS_TIMEOUT_SEC = 4.0      # ⚠ subprocess 에 timeout 이 없으면 스레드가 영영 안 돌아온다
PING_TIMEOUT_SEC = 6.0        # `--timeout 3s` 보다 넉넉히(프로세스 기동분)
FIRST_FILL_WAIT_SEC = 2.0     # 첫 조회에서만 잠깐 기다린다. 그 뒤로는 절대 안 기다린다
EXE_RECHECK_SEC = 60.0        # 나중에 Tailscale 을 깔아도 재시작 없이 알아채게

# Tailscale 이 노드에 주는 주소 대역. 요청이 여기서 왔을 때만 "tailnet 으로 들어왔다"고
# 말할 수 있다. (IPv4 CGNAT 100.64/10, IPv6 ULA fd7a:115c:a1e0::/48)
_TAILNET4 = ip_network("100.64.0.0/10")
_TAILNET6 = ip_network("fd7a:115c:a1e0::/48")

# tailscale ping 출력 파싱.
#   pong from galaxy-s24 (100.x.y.z) via 192.168.0.5:41641 in 7ms
#   pong from galaxy-s24 (100.x.y.z) via DERP(tok) in 63ms
_RE_RTT = re.compile(r"\bin\s+([0-9]+(?:\.[0-9]+)?)\s*ms\b")
_RE_DERP = re.compile(r"via\s+DERP\(([^)]*)\)")
_RE_DIRECT_ADDR = re.compile(r"via\s+(\d{1,3}(?:\.\d{1,3}){3}:\d+|\[[0-9A-Fa-f:]+\]:\d+)")

_BACKEND_REASON = {
    "Running": "",
    "Starting": "starting",
    "Stopped": "stopped",
    "NeedsLogin": "logged-out",
    "NoState": "logged-out",
    "NeedsMachineAuth": "logged-out",
}


def _now_iso() -> str:
    """로컬 타임존 오프셋을 붙인 ISO. 설계서 §7 의 시각 표기가 전부 `+09:00` 꼴이다."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _is_tailnet_ip(raw: str) -> bool:
    try:
        ip = ip_address((raw or "").strip().strip("[]"))
    except Exception:
        return False
    return ip in _TAILNET4 if ip.version == 4 else ip in _TAILNET6


def find_exe(override: str = "") -> str:
    """tailscale 실행 파일 경로. 못 찾으면 빈 문자열.

    게이트웨이(mobile_gateway)가 기동 때 **자기 tailnet 주소**를 알아내는 데도 같은
    탐색이 필요해서 모듈 함수로 뺐다. MobileLink.exe() 는 여기에 캐시만 씌운다 —
    탐색 규칙이 두 벌이 되면 한쪽만 고쳐지고 "왜 저기선 찾는데 여기선 못 찾나"가 된다.
    """
    override = (override or "").strip()
    if override:
        # 설정이 있으면 그것만 본다 — 사용자가 지정한 게 없는데 다른 걸 쓰면
        # "왜 딴 게 도나"를 추적할 수 없다.
        return override if os.path.isfile(override) else (shutil.which(override) or "")
    found = shutil.which("tailscale") or ""
    if found:
        return found
    for base in (os.environ.get("ProgramFiles") or r"C:\Program Files",
                 os.environ.get("ProgramFiles(x86)") or ""):
        if not base:
            continue
        cand = os.path.join(base, "Tailscale", "tailscale.exe")
        if os.path.isfile(cand):
            return cand
    return ""


def self_ipv4(override: str = "", timeout: float = 5.0) -> Tuple[str, str]:
    """이 PC 의 tailnet IPv4. `(ip, reason)` — 못 구하면 ip 는 빈 문자열.

    reason 은 실패 사유 토큰이다(`missing`/`timeout`/`failed`/`stopped`/`no-ip`).
    **왜 못 구했는지를 같이 돌려주는 게 핵심**이다 — 게이트웨이는 이걸 로그에 적어야
    사용자가 "폰에서 안 닿는다" 를 만났을 때 Tailscale 이 꺼진 건지, 안 깔린 건지,
    로그인이 안 된 건지 구분할 수 있다.

    IPv6 는 일부러 안 쓴다. uvicorn 에 IPv6 를 주려면 대괄호 표기와 폰 쪽 URL 조립이
    같이 얽히는데, tailnet 은 노드마다 IPv4 를 항상 주므로 얻을 게 없다.
    """
    exe = find_exe(override)
    if not exe:
        return "", "missing"
    try:
        proc = subprocess.run(
            [exe, "status", "--json"], capture_output=True, timeout=timeout,
            # ⚠ 없으면 기동할 때마다 검은 콘솔이 깜빡인다.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return "", "timeout"
    except Exception as e:
        logger.debug("tailscale status 실행 실패: %s", e)
        return "", "failed"
    try:
        data = json.loads((proc.stdout or b"").decode("utf-8", "replace"))
    except Exception:
        return "", "failed"
    if str(data.get("BackendState") or "") != "Running":
        return "", "stopped"
    for raw in (data.get("Self") or {}).get("TailscaleIPs") or []:
        if _is_tailnet_ip(raw) and ":" not in str(raw):
            return str(raw), ""
    return "", "no-ip"


def _short_name(peer: Dict[str, Any]) -> str:
    """폰에 보여줄 노드 이름. HostName 이 없으면 DNSName 첫 라벨."""
    name = str(peer.get("HostName") or "").strip()
    if name:
        return name
    dns = str(peer.get("DNSName") or "").strip().strip(".")
    return dns.split(".")[0] if dns else ""


def _parse_ping(out: str) -> Dict[str, Any]:
    """ping 출력 한 덩어리 → {path, via, rtt_ms}. 못 읽으면 path=None.

    ⚠ path 와 rtt 를 **함께** 돌려주는 게 핵심이다. 따로 쓰면 다른 경로로 잰 수치를
    엉뚱한 경로 표시에 붙이게 된다(이 파일 머리말 ②).
    """
    res: Dict[str, Any] = {"path": None, "via": None, "rtt_ms": None}
    text = out or ""
    if "pong" not in text:
        return res                      # no matching peer / timeout 등은 판정에 안 쓴다

    m = _RE_DERP.search(text)
    if m:
        res["path"] = "relay"
        region = (m.group(1) or "").strip().strip('"')
        res["via"] = ("DERP " + region).strip()
    elif _RE_DIRECT_ADDR.search(text) or re.search(r"\bdirect\b", text):
        res["path"] = "direct"

    m = _RE_RTT.search(text)
    if m:
        try:
            res["rtt_ms"] = int(round(float(m.group(1))))
        except Exception:
            res["rtt_ms"] = None
    if res["path"] is None:
        res["rtt_ms"] = None            # 경로를 모르면 수치도 내보내지 않는다
    return res


def _parse_status(raw: str) -> Dict[str, Any]:
    """`tailscale status --json` 출력 → 이 모듈이 쓰는 스냅샷.

    ⚠ 종료 코드로 판단하지 않는다. 꺼져 있을 때 tailscale 은 JSON 을 정상적으로 찍고도
    1 을 돌려준다 — rc 만 보면 '알 수 없음'이 되어 `logged-out`/`stopped` 라는 **아는
    사실**을 잃는다. JSON 이 읽히면 그게 정답이다.
    """
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            raise ValueError("not an object")
    except Exception:
        return {"reason": "status-failed", "backend": "", "host": "",
                "self_online": False, "peers": []}

    backend = str(doc.get("BackendState") or "")
    me = doc.get("Self") or {}
    peers = []
    for p in (doc.get("Peer") or {}).values():
        if not isinstance(p, dict):
            continue
        peers.append({
            "name": _short_name(p),
            "dns": str(p.get("DNSName") or "").strip().strip("."),
            "ips": [str(x) for x in (p.get("TailscaleIPs") or [])],
            "os": str(p.get("OS") or ""),
            "online": bool(p.get("Online")),
            "active": bool(p.get("Active")),
            # CurAddr 이 있으면 직결, 없고 Relay 만 있으면 DERP 경유.
            # (tailscale 자신의 status 출력도 정확히 이 순서로 가른다)
            "cur_addr": str(p.get("CurAddr") or ""),
            "relay": str(p.get("Relay") or ""),
        })
    return {
        "reason": _BACKEND_REASON.get(backend, "backend-unknown" if backend else "status-failed"),
        "backend": backend,
        "host": _short_name(me) or "",
        "self_online": bool(me.get("Online")),
        "peers": peers,
    }


class LinkStore:
    """링크 판정의 유일한 출처. 라우트는 여기서 읽기만 한다.

    게이트웨이 없이도 통째로 돌아간다(테스트가 CLI 를 대신 물려 쓴다) — 밖으로 나가는
    구멍은 `_exec` 하나뿐이다.
    """

    def __init__(self, deps):
        self.deps = deps
        self._lock = threading.Lock()

        self._snap: Optional[Dict[str, Any]] = None   # 파싱 끝난 status
        self._snap_mono = 0.0
        self._snap_at = ""                            # 수집 시각(ISO) — 캐시임을 말하는 값
        self._snap_busy = False
        self._first = threading.Event()               # 첫 채움이 끝났는가

        self._ping: Dict[str, Dict[str, Any]] = {}    # target → {path, via, rtt_ms, mono}
        self._ping_busy: set = set()

        self._exe: Optional[str] = None
        self._exe_mono = 0.0
        self._exe_seen = False

        self.probe_count = 0                          # 테스트가 캐시 동작을 볼 수 있게

    # ── 설정 ────────────────────────────────────────────────────────────────
    def _cfg(self) -> Dict[str, Any]:
        try:
            return dict((getattr(self.deps, "app", None).config or {}).get("mobile") or {})
        except Exception:
            return {}

    def _ttl(self, key: str, default: float) -> float:
        try:
            v = float(self._cfg().get(key) or 0)
            return v if v > 0 else default
        except Exception:
            return default

    # ── CLI ─────────────────────────────────────────────────────────────────
    def exe(self) -> str:
        """tailscale 실행 파일. 못 찾으면 빈 문자열.

        결과를 캐시하되 **없다는 결과도 만료시킨다**(EXE_RECHECK_SEC). 나중에 Tailscale 을
        깔았을 때 MIVIS 를 재시작해야 인식된다면, 사용자는 그걸 '안 되는 기능'으로 기억한다.
        """
        now = time.monotonic()
        if self._exe_seen and (now - self._exe_mono) < EXE_RECHECK_SEC:
            return self._exe or ""

        found = find_exe(str(self._cfg().get("tailscale_exe") or ""))
        self._exe, self._exe_mono, self._exe_seen = found, now, True
        return found

    def _exec(self, args: List[str], timeout: float) -> Tuple[str, str]:
        """tailscale CLI 한 번. `(stdout, err)` — err 는 토큰이고 예외는 밖으로 안 나간다.

        여기가 이 모듈에서 밖으로 나가는 **유일한** 구멍이다. 테스트는 이 메서드만
        갈아끼우면 Tailscale 없이 모든 분기를 볼 수 있다.
        """
        exe = self.exe()
        if not exe:
            return "", "missing"
        self.probe_count += 1
        try:
            proc = subprocess.run(
                [exe] + list(args),
                capture_output=True,
                timeout=timeout,
                # ⚠ 없으면 상주 앱이 CLI 를 부를 때마다 검은 콘솔이 깜빡인다.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            return "", "timeout"
        except FileNotFoundError:
            self._exe_seen = False          # 경로가 썩었다 — 다음엔 다시 찾는다
            return "", "missing"
        except Exception as e:
            logger.debug("tailscale 실행 실패(%s): %s", args, e)
            return "", "failed"
        out = (proc.stdout or b"").decode("utf-8", "replace")
        if not out.strip():
            out = (proc.stderr or b"").decode("utf-8", "replace")
        return out, ""

    # ── status 캐시 ─────────────────────────────────────────────────────────
    def _collect(self):
        """status 한 번 수집 → 캐시 교체. 백그라운드 스레드 본문."""
        out, err = self._exec(["status", "--json"], STATUS_TIMEOUT_SEC)
        if err == "missing":
            snap = {"reason": "tailscale-missing", "backend": "", "host": "",
                    "self_online": False, "peers": []}
        elif err == "timeout":
            snap = {"reason": "status-timeout", "backend": "", "host": "",
                    "self_online": False, "peers": []}
        elif err:
            snap = {"reason": "status-failed", "backend": "", "host": "",
                    "self_online": False, "peers": []}
        else:
            snap = _parse_status(out)

        with self._lock:
            self._snap = snap
            self._snap_mono = time.monotonic()
            self._snap_at = _now_iso()
            self._snap_busy = False
        self._first.set()

    def _refresh(self, wait: float = 0.0) -> Tuple[Dict[str, Any], str]:
        """캐시를 돌려주고, 낡았으면 백그라운드로 갈아 끼운다.

        낡은 값을 **그대로 돌려준다**. 갱신을 기다리게 하면 2초마다 오는 pill 요청이
        수집 시간만큼 밀린다 — 신선도는 checked_at 으로 말하면 된다(§1.2 '캐시는 캐시라고').
        기다리는 건 아직 아무것도 없는 첫 요청뿐이고, 그것도 상한이 있다.
        """
        ttl = self._ttl("link_cache_sec", STATUS_TTL_SEC)
        now = time.monotonic()
        with self._lock:
            snap, at = self._snap, self._snap_at
            stale = snap is None or (now - self._snap_mono) > ttl
            spawn = stale and not self._snap_busy
            if spawn:
                self._snap_busy = True
        if spawn:
            threading.Thread(target=self._collect, name="link-status", daemon=True).start()

        if snap is None and wait > 0:
            self._first.wait(wait)
            with self._lock:
                snap, at = self._snap, self._snap_at
        if snap is None:
            return ({"reason": "probing", "backend": "", "host": "",
                     "self_online": False, "peers": []}, _now_iso())
        return snap, at

    # ── ping 캐시 ───────────────────────────────────────────────────────────
    def _measure(self, target: str):
        out, err = self._exec(["ping", "-c", "1", "--timeout", "3s", target], PING_TIMEOUT_SEC)
        res = _parse_ping(out) if not err else {"path": None, "via": None, "rtt_ms": None}
        res["mono"] = time.monotonic()
        with self._lock:
            self._ping[target] = res
            self._ping_busy.discard(target)

    def _rtt(self, target: str) -> Optional[Dict[str, Any]]:
        """신선한 ping 결과. 없으면 None 을 주고 **백그라운드로만** 잰다.

        ⚠ 여기서 결과를 기다리면 안 된다. `tailscale ping` 은 초 단위고 pill 은 2초마다
        온다 — 한 번 기다리기 시작하면 요청이 겹쳐 쌓인다.
        """
        if not target:
            return None
        ttl = self._ttl("link_ping_cache_sec", PING_TTL_SEC)
        now = time.monotonic()
        with self._lock:
            got = self._ping.get(target)
            fresh = got is not None and (now - got.get("mono", 0.0)) <= ttl
            spawn = not fresh and target not in self._ping_busy
            if spawn:
                self._ping_busy.add(target)
        if spawn:
            threading.Thread(target=self._measure, args=(target,),
                             name="link-ping", daemon=True).start()
        return got if fresh else None

    # ── 피어 찾기 ───────────────────────────────────────────────────────────
    def _peer_for(self, snap: Dict[str, Any],
                  client_ip: str) -> Tuple[Optional[Dict[str, Any]], str, bool]:
        """이 요청을 보낸 폰이 tailnet 의 어느 노드인가. `(피어, reason, 살아있는 증거인가)`

        순서가 곧 신뢰도다.
          ① 요청이 온 주소로 맞춘다 — 추측이 아니라 **지금 그 연결**의 증거다(live=True).
          ② 요청 주소가 tailnet 밖이면 거기서 끝낸다. 설정에 폰 이름이 적혀 있어도
             '이 연결'은 tailnet 이 아니다(USB 터널·LAN). 이걸 넘기면 직결로 위장된다.
          ③ 주소를 못 본 경우(내부 호출)에만 설정/추정으로 내려간다. 그건 표를 읽은
             것일 뿐이라 live 가 아니다 — 표가 offline 이라면 그대로 믿어야 한다.
        """
        peers = snap.get("peers") or []
        ip = (client_ip or "").strip()

        if ip:
            if not _is_tailnet_ip(ip):
                return None, "not-tailnet-client", False
            for p in peers:
                if ip in (p.get("ips") or []):
                    return p, "", True
            return None, "peer-unknown", False

        want = str(self._cfg().get("peer") or "").strip().lower()
        if want:
            for p in peers:
                if want in (p["name"].lower(), p["dns"].lower()):
                    return p, "", False
            return None, "peer-unknown", False

        phones = [p for p in peers if p.get("os", "").lower() in ("android", "ios", "iphone")]
        if len(phones) == 1:
            return phones[0], "peer-guessed", False
        return None, "peer-unknown", False

    # ── 답 ──────────────────────────────────────────────────────────────────
    def link(self, client_ip: str = "") -> Dict[str, Any]:
        """`GET /v1/link` 의 본체."""
        snap, checked_at = self._refresh(FIRST_FILL_WAIT_SEC)
        # host 는 status 가 알려주는 tailnet 이름이 정본이고, 모를 때만 OS 호스트명.
        host = snap.get("host") or ""
        if not host:
            try:
                host = socket.gethostname()
            except Exception:
                host = ""
        base: Dict[str, Any] = {
            "ok": True, "state": "unknown", "reason": "", "rtt_ms": None,
            "host": host, "peer": None, "via": None, "checked_at": checked_at,
        }

        if snap.get("reason"):
            # 터널 자체를 모르거나 안 떠 있다 — 여기서 경로를 말하면 전부 지어낸 말이다.
            return {**base, "reason": snap["reason"]}

        peer, why, live = self._peer_for(snap, client_ip)
        if peer is None:
            return {**base, "reason": why}

        base["peer"] = peer["name"] or None

        # 요청 주소로 맞춘 피어(live)는 **지금 이 순간 말을 걸어오고 있다**. 그 연결이
        # 표보다 새 증거이므로 Online=false 를 믿지 않는다. 설정/추정으로 고른 피어는
        # 표를 읽은 것뿐이라 표의 Online 을 그대로 따른다.
        if not live and not peer.get("online"):
            return {**base, "state": "down", "reason": "peer-offline"}

        target = (peer.get("ips") or [""])[0] or peer.get("dns") or ""
        ping = self._rtt(target)

        if ping and ping.get("path"):
            # 측정이 표보다 세다. ping 은 패킷이 **실제로 지나간 길**을 말한다.
            return {**base, "state": ping["path"], "via": ping.get("via"),
                    "rtt_ms": ping.get("rtt_ms"), "reason": why}

        if peer.get("cur_addr"):
            path, via = "direct", None
        elif peer.get("relay"):
            path, via = "relay", ("DERP " + peer["relay"].strip('"')).strip()
        else:
            # 트래픽이 없으면 경로 협상도 없다. '경로 없음'이 아니라 '아직 모름'이다.
            return {**base, "reason": "path-idle"}

        # 경로는 알지만 아직 안 쟀다 — 수치 없이 경로만 말한다. 지어낸 ms 를 붙이지 않는다.
        return {**base, "state": path, "via": via, "reason": why or "rtt-pending"}

    def preflight(self, client_ip: str = "") -> Dict[str, Any]:
        """`GET /v1/preflight` — 부팅 3단 점검을 **서버가 아는 만큼만**.

        홉1·2 는 폰도 자기 쪽에서 판정한다. 그래서 서버는 모르면 unknown 을 주고, PC 쪽이
        확실히 꺼져 있을 때만 warn 으로 그 사실을 얹는다 — bad 로 단정하면 폰은 자기
        터널이 끊긴 줄 알고 엉뚱한 곳을 고치러 간다.
        """
        st = self.link(client_ip)          # 두 엔드포인트가 서로 다른 말을 하지 않게
        reason = st.get("reason") or ""

        # 홉1 — 터널(PC 쪽에서 본 것)
        if reason == "tailscale-missing":
            h1 = ("unknown", "Tailscale 미설치")
        elif reason == "logged-out":
            h1 = ("warn", "PC 쪽 로그아웃")
        elif reason == "stopped":
            h1 = ("warn", "PC 쪽 꺼짐")
        elif reason == "starting":
            h1 = ("warn", "PC 쪽 시작 중")
        elif reason == "probing":
            h1 = ("unknown", "확인 중")
        elif reason in ("status-timeout", "status-failed", "backend-unknown"):
            h1 = ("unknown", "확인 불가")
        else:
            h1 = ("ok", "열림")

        # 홉2 — 경로
        rtt = st.get("rtt_ms")
        if st["state"] == "direct":
            h2 = ("ok", "직결" + (" · %dms" % rtt if rtt is not None else ""))
        elif st["state"] == "relay":
            h2 = ("warn", (st.get("via") or "DERP") + (" · %dms" % rtt if rtt is not None else ""))
        elif st["state"] == "down":
            h2 = ("bad", "피어 오프라인")
        elif reason == "not-tailnet-client":
            h2 = ("unknown", "tailnet 밖에서 들어옴")
        elif reason == "peer-unknown":
            h2 = ("unknown", "폰 노드를 못 찾음")
        elif reason == "path-idle":
            h2 = ("unknown", "경로 미협상")
        else:
            h2 = ("unknown", "확인 불가")

        # 홉3 — MIVIS 본체. 이건 서버만 안다.
        app = getattr(self.deps, "app", None)
        llm = getattr(app, "llm_client", None) is not None
        tts = (getattr(app, "voice_synthesis", None) is not None
               and bool(getattr(app, "tts_enabled", False)))
        if not llm:
            # 폰은 이 응답을 받았으니 서비스가 '무응답'인 건 아니다 — 거짓말하지 않는다.
            h3 = ("bad", "LLM 준비 안 됨")
        elif not tts:
            # 통화는 되지만 목소리가 안 나온다. 실패로 막을 일은 아니고 알려야 할 일이다.
            h3 = ("warn", "음성 없음 · 텍스트만")
        else:
            h3 = ("ok", "응답")

        return {
            "ok": True,
            "checked_at": st.get("checked_at"),
            "hops": [
                {"n": 1, "name": "터널", "state": h1[0], "detail": h1[1], "reason": reason},
                {"n": 2, "name": "경로", "state": h2[0], "detail": h2[1], "reason": reason},
                # 홉3 의 ms 는 폰이 이 요청의 왕복으로 직접 잰다 — 서버가 자기 응답
                # 시간을 재서 알려줘봐야 폰이 겪은 시간이 아니다.
                {"n": 3, "name": "MIVIS", "state": h3[0], "detail": h3[1], "reason": ""},
            ],
        }


def _client_ip(request: Request) -> str:
    """요청이 들어온 주소.

    ⚠ X-Forwarded-For 를 보지 않는다. 이 값은 '직결이냐'를 가르는 근거인데, 헤더는
    호출자가 마음대로 쓴다 — 헤더를 믿으면 아무나 자기를 tailnet 노드로 위장할 수 있다.
    """
    try:
        return (request.client.host or "") if request.client else ""
    except Exception:
        return ""


def register(api, deps):
    """FastAPI 앱에 링크 상태 라우트를 붙이고 LinkStore 를 돌려준다."""
    store = LinkStore(deps)

    # ⚠ `async def` 가 아니다. 첫 요청은 status 수집을 최대 FIRST_FILL_WAIT_SEC 만큼
    # 기다릴 수 있는데, 그걸 이벤트 루프에서 하면 그동안 **다른 요청까지** 멈춘다.
    # 동기 함수로 두면 FastAPI 가 스레드풀에서 돌린다.
    @api.get("/v1/link")
    def link(request: Request):
        deps.auth(request)
        return store.link(_client_ip(request))

    @api.get("/v1/preflight")
    def preflight(request: Request):
        deps.auth(request)
        return store.preflight(_client_ip(request))

    try:
        deps.registry["link"] = store
    except Exception:
        pass

    # 부팅 프리플라이트가 첫 요청에서 기다리지 않게 미리 한 번 데워 둔다(백그라운드).
    try:
        store._refresh(0.0)
    except Exception as e:
        logger.debug("링크 상태 사전 조회 실패(무시): %s", e)

    return store
