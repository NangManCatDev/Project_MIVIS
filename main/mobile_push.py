# -*- coding: utf-8 -*-
"""FCM 웨이크 — 폰을 **깨우기만** 하고, 내용은 tailnet 에서 가져가게 한다.

왜 알림에 내용을 싣지 않는가
----------------------------
Tailscale 위 상시 WebSocket 만으로는 삼성 One UI 절전이 소켓을 죽이는 순간 알림이
끊긴다. 그래서 웨이크는 FCM 으로 보낸다. 그런데 FCM 은 **Google 서버를 지나간다** —
"2번 펌프 기동 지연 건, 어제 로그랑 비교해 뒀어요" 같은 문장을 페이로드에 실으면
업무 내용이 통째로 남의 서버를 경유한다. 그걸 피하는 것이 이 구조의 목적 (b) 다
(설계서 §2.2).

    나가는 것   : id · cat · ts · peek      — 넷뿐이다
    안 나가는 것 : 제목 원문 · 본문 · 수치 · 작업 내용

폰은 깨어난 뒤 tailnet 으로 `GET /v1/events/{id}` 를 해서 진짜 내용을 가져간다.

⚠ **peek 는 없을 수 있다.** 설계서 §7.3 의 미리보기 정책이 `끔` 이면 서버가 아예 안
  싣는다(폰이 감추는 것으로는 늦다 — 그 문자열은 이미 Google 을 지나간 뒤다). 폰은
  peek 키가 없는 웨이크를 정상으로 다뤄야 한다. 나머지 셋은 언제나 있다.

**본문을 싣고 싶어질 날을 코드로 막아 뒀다** — `_assert_wake_only()` 가 전송 직전에
허용 키 밖의 것을 예외로 세우고, `_safe_peek()` 은 미리 정해 둔 문구가 아니면 버린다.
주석으로 부탁해 두면 언젠가 누군가 싣는다.

무엇을 나누고 무엇을 합쳤는가
-----------------------------
    TokenBook     → 나눴다. 네트워크를 모르는 순수 로직이라 그 자체로 검사된다.
    _Credentials  → 나눴다. 서명 방식(google-auth / 표준 라이브러리)과 토큰 캐시가
                    여기 갇힌다. 바깥은 `access_token()` 한 줄만 안다.
    MobilePush    → 합쳤다. 라우트·전송 큐·이벤트 구독이 한 물건에 붙어 있어야
                    게이트웨이가 **하나만** 들고 배선한다.

자격증명이 없는 것이 기본이다
-----------------------------
서비스 계정 JSON 이 없으면 이 모듈은 조용히 비활성된다. 앱은 정상 기동하고,
`/v1/push/status` 가 **왜** 못 보내는지 말한다. 알림이 안 오는 것보다 나쁜 건
"보냈다"고 답해 놓고 안 보내는 것이다(설계서 §1.2 상태 정직성).

이벤트에 붙는 시점
------------------
`register()` 는 모듈 등록 순서를 모른다. 그래서 이벤트 발행기는 `deps.registry` 에서
**호출 시점에** 꺼낸다. 게이트웨이가 배선을 끝낸 뒤 `store.attach()` 를 한 번 더
불러 주면 확실하다 — 몇 번을 불러도 구독은 한 번만 된다.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ⚠ 모듈 최상단이어야 한다. 이 파일은 `from __future__ import annotations` 라 애노테이션이
# 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 해석한다. 함수 안에서
# import 하면 `Request` 를 못 찾아 경로 인자를 쿼리 파라미터로 오인하고, 이 모듈의
# 모든 엔드포인트가 422 로 죽는다(이 저장소에서 실제로 겪은 사고다).
from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

# ─── FCM ─────────────────────────────────────────────────────────────────────
FCM_SEND_URL = "https://fcm.googleapis.com/v1/projects/%s/messages:send"
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"

# ─── 페이로드 계약 (설계서 §7.3) ─────────────────────────────────────────────
WAKE_KEYS = ("id", "cat", "ts", "peek")
CATS = ("대화", "작업", "일정", "시스템")
# peek 는 분류에서 **유도**한다. 이벤트 제목을 그대로 쓰지 않는다.
PEEK_BY_CAT = {
    "대화": "새 메시지",
    "작업": "작업 완료",
    "일정": "일정 알림",
    "시스템": "시스템 알림",
}
PEEK_OTHER = "알림"
PEEK_TEST = "테스트 웨이크"
SAFE_PEEKS = frozenset(list(PEEK_BY_CAT.values()) + [PEEK_OTHER, PEEK_TEST])
# 채널 우선순위(설계서 F-6). 대화·시스템은 지금 봐야 하는 것, 작업·일정은 아니다.
HIGH_CATS = ("대화", "시스템")

# ─── 미리보기 정책 (설계서 §7.3) ─────────────────────────────────────────────
# `항상` / `연결됐을 때만` / `끔`. 설정 `mobile.fcm.peek` 로 받는다.
#
# ⚠ 이 정책을 '폰이 알아서 감추면 되는 것'으로 다루면 늦는다. peek 는 **Google 을 이미
#   지나간 뒤**라, 폰이 잠금화면에서 감춰도 문자열이 남의 서버를 거친 사실은 안 바뀐다.
#   그래서 `끔` 은 서버에서 아예 안 싣는다(키 자체가 없다).
#   `연결됐을 때만` 은 성격이 다르다 — 그건 **그릴 때** 판정해야 하는 조건이고(연결
#   여부는 순간마다 바뀐다) 그 순간을 아는 쪽은 폰뿐이다. 서버가 웨이크를 만들 때의
#   연결 상태로 미리 정해 버리면 오히려 틀린다. 그래서 이 값은 라벨을 실어 보내고
#   표시 여부는 폰이 정한다 — peek 는 분류에서 유도한 고정 라벨이라 그래도 안전하다.
PEEK_POLICY_ALWAYS = "항상"
PEEK_POLICY_LINKED = "연결됐을 때만"
PEEK_POLICY_OFF = "끔"
PEEK_POLICIES = (PEEK_POLICY_ALWAYS, PEEK_POLICY_LINKED, PEEK_POLICY_OFF)
_PEEK_ALIASES = {
    "always": PEEK_POLICY_ALWAYS, "on": PEEK_POLICY_ALWAYS, "항상": PEEK_POLICY_ALWAYS,
    "linked": PEEK_POLICY_LINKED, "connected": PEEK_POLICY_LINKED,
    "when_linked": PEEK_POLICY_LINKED, "연결됐을 때만": PEEK_POLICY_LINKED,
    "off": PEEK_POLICY_OFF, "none": PEEK_POLICY_OFF, "never": PEEK_POLICY_OFF,
    "끔": PEEK_POLICY_OFF, "꺼짐": PEEK_POLICY_OFF,
}

# ─── 한도 ────────────────────────────────────────────────────────────────────
MAX_WAKE_BYTES = 512        # FCM 한도(4KB)의 한참 아래. 이걸 넘으면 뭔가 실렸다는 뜻이다
MAX_ID_LEN = 64
MAX_TS_LEN = 40
MAX_TOKEN_LEN = 4096        # FCM 등록 토큰은 200자 안팎. 이건 상한이지 기대값이 아니다
MAX_TOKENS = 16             # 기기 하나를 쓰는 1인 시스템이다. 이보다 많으면 지운 적이 없는 것
MAX_PENDING_WAKES = 128     # 전송이 막혀도 메모리가 무한히 늘지 않게
TOKEN_SKEW_SEC = 60         # access token 은 만료 60초 전에 갈아 끼운다
HTTP_TIMEOUT = 10.0
# ⚠ 값과 근거가 어긋나 있었다 — 86400초는 하루인데 주석은 '사흘'이라 적혀 있었다.
#   숫자를 사흘로 늘리면 전송 동작이 바뀌므로(FCM 이 그만큼 보관한다) **주석을 값에 맞췄다.**
#   하루 지나 도착한 웨이크는 열어 봐야 이미 읽은 항목이다.
WAKE_TTL_SEC = 86400        # 하루. 이 값을 고칠 거면 위 근거도 같이 고쳐라
RECENT_IDS = 64             # 같은 이벤트가 두 번 발행돼도 폰은 한 번만 운다
CRED_RECHECK_SEC = 3.0      # 자격증명 재확인 간격. 이보다 잦으면 디스크만 때린다

TOKEN_FILE = "mobile_push_tokens.json"

_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,%d}$" % MAX_ID_LEN)
_TS_RE = re.compile(r"^[0-9TtZz:+. -]{1,%d}$" % MAX_TS_LEN)


class PushError(Exception):
    """보낼 수 없다. 메시지는 사람이 읽고 고칠 수 있는 문장이어야 한다."""


class PushPayloadError(PushError):
    """웨이크로 만들 수 없는 이벤트 — 또는 실으면 안 되는 것이 실렸다."""


class PushStoreError(PushError):
    """기기 등록부를 **저장하지 못했다**.

    ⚠ 예전엔 이 실패를 `logger.error` 로 삼키고 `add()` 가 True 를 돌려줬다. 그러면
      `/v1/push/register` 가 `ok:true, tokens:1` 로 답하는데 파일은 안 생기고, 재시작하면
      등록 기기가 0대다 — **폰은 등록 성공을 봤는데 알림이 영영 안 온다.** 이 조용한
      거짓말을 막으려고 예외로 세운다. 라우트는 이걸 받아 5xx + 사유로 답해야 한다.
    """


_warned: set = set()


def _warn_once(key: str, msg: str, *args):
    """같은 사유를 반복해서 남기지 않는다. 이벤트마다 남으면 로그가 도배되고,
    도배된 로그는 아무도 안 읽는다."""
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(msg, *args)


def _as_dict(raw: Any) -> Dict[str, Any]:
    """dict 이면 그대로, 아니면 빈 dict.

    ⚠ 남이 준 JSON 의 **모양을 믿지 마라.** FCM 응답도, 설정 파일도, 등록부 파일도
      계약대로 생겼으리라 가정하고 `.get()` 을 부르면 문자열/리스트가 왔을 때 그 자리에서
      AttributeError 가 난다. 그 예외는 보통 진단 경로(`/v1/push/test`)에서 터지므로
      "왜 알림이 안 오지"를 물었을 때 500 이 돌아온다 — 사유 대신 스택트레이스가 온다.
    """
    return raw if isinstance(raw, dict) else {}


_FALSEY = {"0", "false", "no", "off", "n", "끔", "꺼짐", "아니오", "안함"}


def _cfg_bool(raw: Any, default: bool = True) -> bool:
    """설정값의 참/거짓. `False` 만 보면 `"false"` 와 `0` 이 안 먹는다.

    ⚠ config.json 은 사람이 손으로 고치는 파일이라 `"enabled": "false"` 가 흔하다.
      예전엔 `is False` 만 봐서, 껐다고 생각한 사용자에게 알림이 계속 갔다.
    """
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    val = str(raw).strip().lower()
    if not val:
        return default
    return val not in _FALSEY


def _peek_policy(raw: Any) -> str:
    """설정 `mobile.fcm.peek` → 정책 셋 중 하나(설계서 §7.3). 모르면 `항상`."""
    val = str(raw or "").strip()
    if not val:
        return PEEK_POLICY_ALWAYS
    if val in PEEK_POLICIES:
        return val
    hit = _PEEK_ALIASES.get(val.lower())
    if hit:
        return hit
    _warn_once("peekpolicy:" + val[:16],
               "모르는 미리보기 정책이라 '%s' 로 본다: %r (설정 mobile.fcm.peek — %s)",
               PEEK_POLICY_ALWAYS, val[:16], " / ".join(PEEK_POLICIES))
    return PEEK_POLICY_ALWAYS


# ══════════════════════════════════════════════════════════════════════════════
# 페이로드 — 여기서 걸러지지 않은 것은 Google 을 지나간다
# ══════════════════════════════════════════════════════════════════════════════

def _safe_id(raw: Any) -> str:
    """이벤트 id. **고치지 않는다** — 몰래 다듬으면 폰이 엉뚱한 걸 인출한다.

    id 는 폰이 tailnet 에서 진짜 내용을 가져올 때 쓰는 열쇠다. 이상한 문자가 섞였다면
    그건 다듬어서 보낼 게 아니라 보내지 말아야 할 것이다.
    """
    val = str(raw or "").strip()
    if not _ID_RE.match(val):
        raise PushPayloadError(
            "이벤트 id 가 웨이크에 실을 수 없는 형태다(%r) — 폰이 이 id 로 내용을 "
            "인출하므로 임의로 고치지 않는다" % (val[:40],))
    return val


def _safe_cat(raw: Any) -> str:
    """분류. 아는 넷이 아니면 **웨이크를 만들지 않는다.**

    예전엔 모르는 분류를 `'기타'` 로 접어 내보냈다. 그건 계약에 없는 값이다 —
    설계서 §7.2/§7.3/F-6 과 프로토타입(mivis_mobile_v9.html `CATS`)이 어휘를 정확히
    넷으로 못박고, 폰의 알림 채널도 그 넷뿐이다. `기타` 채널은 폰에 없다.

    왜 '거절'이고 왜 '넷 중 하나로 바꾸기'가 아닌가
      · 없는 채널로 보낸 알림은 Android 가 **조용히 버린다.** 즉 `기타` 로 접는 건
        "보냈다"고 세어 놓고 폰에는 아무것도 안 뜨는, 가장 나쁜 종류의 성공이었다.
      · 그렇다고 아는 넷 중 하나로 갈아 끼우면 사용자가 **꺼 둔 채널**로 새 나가거나
        엉뚱한 채널에서 울린다. 분류를 지어내는 것은 서버의 몫이 아니다.
      · 이벤트 저장소(mobile_events.publish)는 이미 넷만 받는다. 여기에 다섯 번째가
        보였다면 그건 위쪽의 버그이거나 손으로 만든 이벤트다. 접어서 숨기면 그 버그가
        영영 안 보인다 — 그래서 예외로 세우고 로그로 드러낸다.

    ⚠ 분류를 늘릴 거면 CATS · mobile_events.CATS · 폰의 알림 채널 · 설계서를 **함께**
      늘려라. 여기만 늘리면 폰에 채널이 없어 조용히 사라진다.
    """
    val = str(raw or "").strip()
    if val in CATS:
        return val
    raise PushPayloadError(
        "모르는 이벤트 분류라 웨이크를 만들지 않는다(%r) — 폰의 알림 채널은 %s 넷뿐이라 "
        "다른 값은 조용히 버려진다 (분류를 늘렸다면 mobile_push.CATS 도 늘려야 한다)"
        % (val[:24], "/".join(CATS)))


def _safe_peek(raw: Any, cat: str) -> str:
    """미리보기 문구. **이벤트 제목을 그대로 쓰지 않는다.**

    peek 는 Google 을 지나가는 유일한 '사람이 읽는 문자열'이다. 그래서 원문이 아니라
    분류에서 유도한 고정 문구만 쓴다. 호출자가 다른 걸 넣어도 미리 정해 둔 안전 문구가
    아니면 버린다 — '무해한 제목까지만'을 매번 사람의 판단에 맡기면 언젠가 샌다.
    """
    # cat 은 _safe_cat 을 통과한 넷 중 하나라 PEEK_OTHER 까지 갈 일은 없다. 그래도 남겨
    # 둔다 — 이 함수만 따로 부르는 날 빈 문구가 나가는 것보다 '알림'이 낫다.
    fallback = PEEK_BY_CAT.get(cat, PEEK_OTHER)
    val = str(raw or "").strip()
    if not val:
        return fallback
    if val in SAFE_PEEKS:
        return val
    _warn_once("peek", "이벤트가 자기 문구를 peek 에 실으려 했다 — 버리고 '%s' 로 보낸다 "
                       "(본문은 Google 을 경유하지 않는다)", fallback)
    return fallback


def _safe_ts(raw: Any) -> str:
    """발생 시각. 정렬용 부속이라 이상하면 지금 시각으로 갈음한다(웨이크는 보낸다)."""
    val = str(raw or "").strip()
    if val and _TS_RE.match(val):
        return val
    return datetime.now().astimezone().isoformat(timespec="seconds")


def wake_payload(event: Dict[str, Any]) -> Dict[str, str]:
    """활동 이벤트(§7.2) → 웨이크 페이로드(§7.3).

    입력에는 title·sub·acts 가 다 들어 있다. **넷만 꺼내 간다.** 나머지는 여기서 끝난다.

    여기서는 설정을 모른다(순수 함수라 그 자체로 검사된다). 미리보기 정책 `끔` 으로
    peek 를 빼는 일은 store 가 `_apply_peek_policy()` 로 한 번 더 한다.
    """
    if not isinstance(event, dict):
        raise PushPayloadError("이벤트가 dict 가 아니다: %r" % type(event).__name__)
    cat = _safe_cat(event.get("cat"))
    data = {
        "id": _safe_id(event.get("id")),
        "cat": cat,
        "ts": _safe_ts(event.get("ts")),
        "peek": _safe_peek(event.get("peek"), cat),
    }
    _assert_wake_only(data)
    return data


def _assert_wake_only(data: Dict[str, Any]):
    """전송 직전의 마지막 문. 허용 키 밖의 것이 보이면 **보내지 않고 예외로 세운다**.

    ⚠ 이 검사를 '어차피 wake_payload 가 넷만 만드는데'라며 지우지 마라. 언젠가 누군가
      "제목만 살짝" 하고 키를 하나 더 넣는다. 그때 조용히 나가는 대신 여기서 죽어야 한다.
    """
    extra = sorted(set(data) - set(WAKE_KEYS))
    if extra:
        raise PushPayloadError(
            "웨이크에 실을 수 없는 키: %s — FCM 페이로드는 %s 넷뿐이다"
            % (", ".join(extra), "/".join(WAKE_KEYS)))
    for k, v in data.items():
        if not isinstance(v, str):
            raise PushPayloadError("웨이크 값은 문자열이어야 한다: %s=%r" % (k, v))
    size = len(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    if size > MAX_WAKE_BYTES:
        raise PushPayloadError("웨이크가 너무 크다(%d바이트) — 본문이 실렸을 가능성이 높다" % size)


def _priority(cat: str) -> str:
    """FCM android.priority. 대화·시스템만 high(설계서 F-6 채널 표)."""
    return "high" if cat in HIGH_CATS else "normal"


# ══════════════════════════════════════════════════════════════════════════════
# 기기 등록부
# ══════════════════════════════════════════════════════════════════════════════

class TokenBook:
    """등록된 폰의 FCM 토큰. 네트워크를 모른다 — 그래서 이 부분만 따로 검사된다.

    ⚠ 이 파일은 '이 폰에 알림을 보낼 수 있는 권한'이다. 상태 폴더 밖으로 내보내지 말고
      응답에도 싣지 마라(개수만 — `/v1/push/status`).
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._load()

    # ─── 파일 ───────────────────────────────────────────────────────────────
    def _load(self):
        """등록부를 읽는다. **어떤 모양이 와도 죽지 않는다.**

        ⚠ 예전엔 try 가 `json.loads` 까지만 감쌌다. 그래서 파일이 문법적으로는 멀쩡하되
          모양이 다르면(`[]` · `null` · `123` · `"hello"` · `{"tokens":"abc"}` ·
          `{"tokens":["abc"]}`) 그 다음 줄에서 AttributeError 가 나고, 그 예외가
          `MobilePush.__init__` 밖으로 새어 **모바일 게이트웨이의 push 모듈 등록이
          통째로 실패**했다. 등록부 한 줄이 이상하다고 알림 기능 전체를 잃을 이유는 없다.
          모양이 기대와 다르면 빈 등록부로 시작하고, 그 사실만 로그로 남긴다
          (폰이 앱을 켤 때 다시 등록하므로 저절로 복구된다).
        """
        try:
            if not self.path.is_file():
                return
            raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        except Exception as e:
            # 깨진 등록부로 앱을 세우지 않는다. 폰이 다시 등록하면 복구된다.
            logger.warning("푸시 등록부를 읽을 수 없다(%s): %s — 빈 상태로 시작한다", self.path, e)
            return
        if not isinstance(raw, dict):
            logger.warning("푸시 등록부의 최상위가 dict 가 아니다(%s: %s) — 빈 등록부로 "
                           "시작한다. 폰이 다시 등록하면 복구된다",
                           self.path, type(raw).__name__)
            return
        rows = raw.get("tokens")
        if rows is None:
            return                       # 아직 등록이 없는 파일이다. 고장이 아니다
        if not isinstance(rows, list):
            logger.warning("푸시 등록부의 tokens 가 목록이 아니다(%s: %s) — 빈 등록부로 "
                           "시작한다. 폰이 다시 등록하면 복구된다",
                           self.path, type(rows).__name__)
            return
        skipped = 0
        for row in rows:
            if not isinstance(row, dict):
                skipped += 1             # 문자열 목록 등 — 여기서 .get 을 부르면 죽는다
                continue
            tok = str(row.get("token") or "").strip()
            if tok:
                self._rows[tok] = dict(row, token=tok)
            else:
                skipped += 1
        if skipped:
            logger.warning("푸시 등록부에서 알아볼 수 없는 항목 %d건을 건너뛰었다(%s)",
                           skipped, self.path)

    def _save(self):
        """원자적으로 쓴다 — 쓰다 죽으면 등록부가 반쪽이 되고, 반쪽이면 못 읽는다.

        ⚠ 실패를 삼키지 마라. 예전엔 여기서 예외를 `logger.error` 로 먹었고, 그래서
          `add()` 가 성공을 돌려줘 `/v1/push/register` 가 `ok:true` 로 답했다. 파일은
          안 생겼으니 재시작하면 등록 기기 0대 — **폰은 등록됐다고 믿는데 알림은 영영
          안 온다.** 실패는 위로 올려서 라우트가 5xx 로 답하게 한다.
        """
        payload = {"version": 1, "tokens": list(self._rows.values())}
        tmp = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(str(tmp), str(self.path))
        except Exception as e:
            logger.error("푸시 등록부 저장 실패(%s): %s", self.path, e)
            raise PushStoreError("기기 등록부를 저장하지 못했다(%s): %s" % (self.path, e))

    # ─── 조작 ───────────────────────────────────────────────────────────────
    def add(self, token: str, platform: str = "android") -> bool:
        """등록/갱신. 새로 들어왔으면 True.

        같은 토큰 재등록은 갱신만 한다 — 폰은 앱을 켤 때마다 등록을 다시 부른다.

        ⚠ 저장에 실패하면 `PushStoreError` 를 올린다(True 를 돌려주지 않는다). 메모리에는
          남겨 둔다 — 이번 실행 동안은 알림이 실제로 가기 때문이다. 하지만 그건 재시작하면
          사라지므로 **호출자는 반드시 실패로 답해야 한다**(라우트가 5xx + 사유).
        """
        token = (token or "").strip()
        if not token:
            raise ValueError("빈 토큰")
        if len(token) > MAX_TOKEN_LEN:
            raise ValueError("토큰이 너무 길다(%d자)" % len(token))
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock:
            fresh = token not in self._rows
            row = self._rows.get(token) or {"token": token, "first_seen": now}
            row["platform"] = (platform or "android").strip()[:16] or "android"
            row["last_seen"] = now
            self._rows[token] = row
            # 오래된 것부터 밀어낸다. 상한이 없으면 지우지 않는 한 영원히 쌓인다.
            if len(self._rows) > MAX_TOKENS:
                old = sorted(self._rows.values(), key=lambda r: r.get("last_seen") or "")
                for r in old[:len(self._rows) - MAX_TOKENS]:
                    self._rows.pop(r["token"], None)
                logger.info("푸시 등록 기기가 %d대를 넘어 오래된 것을 밀어냈다", MAX_TOKENS)
            self._save()
        return fresh

    def remove(self, token: str) -> bool:
        """등록 해제. 저장 실패는 `PushStoreError` 로 올린다(add 와 같은 이유)."""
        with self._lock:
            gone = self._rows.pop((token or "").strip(), None) is not None
            if gone:
                self._save()
        return gone

    def drop(self, token: str, reason: str) -> bool:
        """FCM 이 '그런 기기 없다'고 한 토큰을 지운다.

        ⚠ 폰을 재설치하면 옛 토큰은 **영원히** 실패한다. 안 지우면 이벤트마다 실패가
          한 건씩 쌓이고, 나중엔 진짜 고장이 그 소음에 묻힌다.

        ⚠ 여기서는 저장 실패를 **삼킨다.** 이 함수는 전송 루프 한가운데서 불린다 —
          예외를 올리면 뒤에 남은 멀쩡한 기기들이 이번 웨이크를 통째로 못 받는다.
          메모리에서는 이미 빠졌으니 이번 실행 동안은 조용하고, 재시작하면 죽은 토큰이
          되살아나 다시 한 번 실패하고 다시 지워질 뿐이다(로그에는 남는다).
        """
        try:
            gone = self.remove(token)
        except PushStoreError as e:
            logger.error("죽은 토큰(%s)을 지웠지만 등록부를 저장하지 못했다 — 재시작하면 "
                         "되살아난다: %s", reason, e)
            gone = True                  # pop 은 이미 됐다. 이번 실행 동안은 지워진 상태다
        if gone:
            logger.info("푸시 토큰 삭제(%s) — 그 기기는 더 이상 이 앱을 갖고 있지 않다", reason)
            return True
        return False

    def tokens(self) -> List[str]:
        with self._lock:
            return list(self._rows.keys())

    def count(self) -> int:
        with self._lock:
            return len(self._rows)


# ══════════════════════════════════════════════════════════════════════════════
# 자격증명 — 서비스 계정 → access token
# ══════════════════════════════════════════════════════════════════════════════

def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def jwt_assertion(email: str, private_key_pem: str, token_uri: str,
                  scope: str = FCM_SCOPE, now: Optional[int] = None) -> str:
    """서비스 계정 JWT(RS256). google-auth 가 없을 때 쓰는 표준 라이브러리 경로.

    ⚠ 이 경로는 google-auth 가 깔려 있으면 한 번도 안 돌아간다 — 그래서 배포 환경이
      바뀌어 여기로 떨어지는 날 처음 터진다. 테스트가 서명 검증까지 하는 이유다.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    iat = int(now if now is not None else time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": email,
        "scope": scope,
        "aud": token_uri,
        "iat": iat,
        "exp": iat + 3600,          # 구글이 받아 주는 상한이 1시간이다
    }
    signing_input = (
        _b64u(json.dumps(header, separators=(",", ":")).encode("utf-8")) + "." +
        _b64u(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    ).encode("ascii")
    key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    sig = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return signing_input.decode("ascii") + "." + _b64u(sig)


def _signer_mode() -> Tuple[str, str]:
    """무엇으로 서명할 수 있는가. ('', 사유) 면 서명할 방법이 없다."""
    try:
        from google.oauth2 import service_account          # noqa: F401
        import google.auth.transport.requests              # noqa: F401
        return "google-auth", ""
    except Exception:
        pass
    try:
        from cryptography.hazmat.primitives import hashes  # noqa: F401
        from cryptography.hazmat.primitives.asymmetric import padding  # noqa: F401
        return "stdlib", ""
    except Exception as e:
        return "", ("RS256 서명을 할 수 없다 — google-auth 도 cryptography 도 없다 (%s)" % e)


def _expiry_ts(expiry) -> float:
    """google-auth 의 만료 시각 → epoch 초.

    ⚠ google-auth 의 `creds.expiry` 는 **naive UTC** datetime 이다. 그냥 `.timestamp()` 를
      부르면 파이썬이 그걸 **로컬 시각**으로 읽어 KST 에서는 9시간 과거가 된다. 그러면
      캐시가 늘 만료된 것으로 보여 이벤트마다 토큰을 새로 받는다(느려지고, 구글은 남용으로
      본다). 눈에 안 띄는 고장이라 따로 떼어 검사한다.
    """
    if expiry is None:
        return time.time() + 3600
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry.timestamp()


class _Credentials:
    """access token 하나를 만들고 **캐시한다**.

    ⚠ 이벤트마다 토큰을 새로 받으면 안 된다. 왕복이 하나 더 붙고, 구글은 이걸 남용으로
      본다. 만료 60초 전까지 그대로 쓴다.
    """

    def __init__(self, project_id: str, sa_path: Path, email: str,
                 private_key: str, token_uri: str, mode: str):
        self.project_id = project_id
        self.sa_path = sa_path
        self.email = email
        self.mode = mode
        self._key = private_key
        self._token_uri = token_uri or GOOGLE_TOKEN_URI
        self._lock = threading.Lock()
        self._token = ""
        self._exp = 0.0

    def access_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._exp - TOKEN_SKEW_SEC:
                return self._token
            token, exp = self._mint()
            if not token:
                raise PushError("access token 을 받지 못했다")
            self._token, self._exp = token, exp
            return token

    def invalidate(self):
        """캐시한 토큰을 버린다. 다음 `access_token()` 이 새로 발급한다.

        ⚠ FCM 이 401(UNAUTHENTICATED)을 줘도 캐시를 안 버리면, 만료 시각을 믿고 최대
          한 시간 동안 **모든** 웨이크가 같은 죽은 토큰으로 나가 전부 실패한다. 서버 시계가
          어긋났거나 구글이 토큰을 미리 폐기한 경우가 그렇다 — 만료 전에도 죽을 수 있다.
        """
        with self._lock:
            self._token, self._exp = "", 0.0

    # ─── 발급 ───────────────────────────────────────────────────────────────
    def _mint(self) -> Tuple[str, float]:
        if self.mode == "google-auth":
            return self._mint_google_auth()
        return self._mint_stdlib()

    def _mint_google_auth(self) -> Tuple[str, float]:
        from google.oauth2 import service_account
        import google.auth.transport.requests as gart
        try:
            creds = service_account.Credentials.from_service_account_file(
                str(self.sa_path), scopes=[FCM_SCOPE])
            creds.refresh(gart.Request())
        except Exception as e:
            raise PushError("google-auth 로 access token 발급 실패: %s" % e)
        return str(creds.token or ""), _expiry_ts(getattr(creds, "expiry", None))

    def _mint_stdlib(self) -> Tuple[str, float]:
        assertion = jwt_assertion(self.email, self._key, self._token_uri)
        body = urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        })
        status, parsed = _post_form(self._token_uri, body.encode("ascii"))
        if status != 200:
            raise PushError("token endpoint 가 %s 로 답했다: %s"
                            % (status, parsed.get("error_description") or parsed))
        return str(parsed.get("access_token") or ""), time.time() + float(parsed.get("expires_in") or 3600)


def _sa_path(cfg: Dict[str, Any], base_dir: Optional[Path] = None) -> Optional[Path]:
    """설정의 service_account 경로를 푼다. 상대경로는 **상태 폴더 기준**이다.

    ⚠ 예전엔 `Path.cwd()` 기준이었다. cwd 는 `python run.py` 로 띄울 때와 exe 로 띄울 때가
      다르다(전자는 레포 루트, 후자는 실행 위치). 그래서 같은 설정인데 개발 PC 에서는
      알림이 가고 배포본에서는 '서비스 계정 파일이 없음'이 떴다. 이 저장소의 규칙대로
      상태 파일은 `deps.state_dir()` 아래 둔다 — 등록부(mobile_push_tokens.json)와 같은 곳.
    """
    raw = str(cfg.get("service_account") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    return Path(base_dir or Path.cwd()) / path


def _load_credentials(cfg: Dict[str, Any],
                      base_dir: Optional[Path] = None) -> Tuple[Optional[_Credentials], str]:
    """설정에서 자격증명을 세운다. (None, 사유) 면 이 모듈은 비활성이다.

    **없는 것이 기본이다.** 여기서 돌려주는 사유가 곧 `/v1/push/status` 의 reason 이고,
    사용자가 '알림이 왜 안 오지'를 화면에서 찾는 유일한 근거다.
    """
    if not _cfg_bool(cfg.get("enabled"), True):
        return None, "설정에서 꺼져 있음 (mobile.fcm.enabled=false)"
    path = _sa_path(cfg, base_dir)
    if path is None:
        return None, "서비스 계정 파일이 지정되지 않음 (mobile.fcm.service_account)"

    if not path.is_file():
        return None, "서비스 계정 파일이 없음: %s" % path
    try:
        sa = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return None, "서비스 계정 파일을 읽을 수 없음: %s" % e
    # ⚠ 남의 파일 모양을 믿지 않는다 — dict 가 아니면 아래 .get 에서 AttributeError 가 나고
    #   그 예외가 __init__ 밖으로 새어 푸시 모듈 등록 자체가 실패한다(사유도 안 남는다).
    if not isinstance(sa, dict):
        return None, "서비스 계정 JSON 의 모양이 아님(%s): %s" % (type(sa).__name__, path)

    email = str(sa.get("client_email") or "").strip()
    key = str(sa.get("private_key") or "")
    if not email or not key:
        return None, "서비스 계정 JSON 에 client_email/private_key 가 없음"
    project = str(cfg.get("project_id") or sa.get("project_id") or "").strip()
    if not project:
        return None, "Firebase 프로젝트 id 를 알 수 없음 (mobile.fcm.project_id)"

    mode, why = _signer_mode()
    if not mode:
        return None, why
    return _Credentials(project, path, email, key,
                        str(sa.get("token_uri") or GOOGLE_TOKEN_URI), mode), ""


def _cred_fingerprint(cfg: Dict[str, Any], base_dir: Optional[Path] = None) -> tuple:
    """설정+파일이 **바뀌었는지**만 알아보는 값. 파일 내용은 읽지 않는다(stat 한 번).

    자격증명을 다시 세울지 말지 여기서 판단한다. 지문이 같으면 아무것도 안 한다 —
    캐시한 access token 을 살려 두려는 것이고(재발급은 구글이 남용으로 본다),
    파일을 매번 읽어 디스크를 때리지 않으려는 것이다.
    """
    path = _sa_path(cfg, base_dir)
    stat = None
    if path is not None:
        try:
            st = path.stat()
            stat = (st.st_mtime_ns, st.st_size)
        except Exception:
            stat = None                  # 아직 없는 파일 — 생기면 지문이 바뀐다
    return (_cfg_bool(cfg.get("enabled"), True),
            str(cfg.get("service_account") or ""),
            str(path or ""),
            str(cfg.get("project_id") or ""),
            stat)


# ══════════════════════════════════════════════════════════════════════════════
# HTTP — 표준 라이브러리로 충분하다
# ══════════════════════════════════════════════════════════════════════════════

def _read_json(body: bytes) -> Dict[str, Any]:
    try:
        parsed = json.loads(body.decode("utf-8") or "{}")
        return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except Exception:
        return {"raw": body.decode("utf-8", "replace")[:200]}


def _request(req: "urllib.request.Request") -> Tuple[int, Dict[str, Any]]:
    """status 0 은 **네트워크가 안 됐다**는 뜻이다 — 토큰 탓이 아니므로 지우면 안 된다."""
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return int(getattr(r, "status", 200) or 200), _read_json(r.read())
    except urllib.error.HTTPError as e:
        try:
            return int(e.code), _read_json(e.read())
        except Exception:
            return int(e.code), {}
    except Exception as e:
        return 0, {"error": {"message": str(e)}}


def post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """FCM 으로 한 건. 테스트가 갈아 끼우는 자리라 모듈 최상단에 둔다."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json; charset=UTF-8")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    return _request(req)


def _post_form(url: str, body: bytes) -> Tuple[int, Dict[str, Any]]:
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    return _request(req)


def _fcm_error_code(parsed: Any) -> str:
    """응답에서 FCM 고유 오류코드를 캔다(UNREGISTERED 등).

    HTTP status 만 보면 '토큰이 죽었다'와 '지금 구글이 아프다'를 구분 못 한다.

    ⚠ **응답 본문의 모양을 믿지 마라.** FCM 계약은 `error` 가 객체지만, 중간 프록시나
      게이트웨이(tailnet 앞단, 회사 프록시, 로드밸런서)는 `{"error": "upstream unavailable"}`
      처럼 **문자열**을 준다. `details` 도 dict 나 문자열로 오는 구현이 있다. 예전 코드는
      그걸 그대로 `.get()` 했고, 그래서 `/v1/push/test` 가 **502+사유가 아니라 500** 으로
      터졌다 — '알림이 왜 안 오지'를 물었더니 사유 대신 스택트레이스가 온 셈이다.
      코드를 못 캐면 빈 문자열이면 된다. 사유는 `_fcm_error_message` 가 싣는다.
    """
    err = _as_dict(parsed).get("error")
    if not isinstance(err, dict):
        return ""                        # 문자열 error 등 — 코드가 아니라 사유다
    details = err.get("details")
    if isinstance(details, list):
        for det in details:
            code = _as_dict(det).get("errorCode")
            if code:
                return str(code)
    elif isinstance(details, dict):      # 목록을 안 감싸고 하나만 주는 구현도 있다
        code = details.get("errorCode")
        if code:
            return str(code)
    status = err.get("status")
    return str(status) if isinstance(status, (str, int)) and status != "" else ""


def _fcm_error_message(parsed: Any, http_status: int) -> str:
    """실패 사유 한 줄. 사람이 읽고 고칠 수 있어야 한다.

    ⚠ 여기서도 모양을 가정하지 않는다. 계약을 안 지킨 본문이 왔다는 사실 **자체가
      진단 정보**라, 못 알아보면 버리지 말고 잘라서 실어 보낸다(구글이 아니라 중간
      프록시가 답하고 있다는 걸 그걸로 알아챈다).
    """
    err = _as_dict(parsed).get("error")
    if isinstance(err, dict):
        msg = err.get("message")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()[:200]
        code = _fcm_error_code(parsed)
        if code:
            return code
        if err:
            return ("FCM 이 알아볼 수 없는 error 를 줬다: %s" % json.dumps(
                err, ensure_ascii=False, default=str))[:200]
    elif isinstance(err, str) and err.strip():
        return err.strip()[:200]
    elif err not in (None, "", [], {}):
        return ("FCM 이 error 를 %s 로 줬다: %r" % (type(err).__name__, err))[:200]
    raw = _as_dict(parsed).get("raw")    # _read_json 이 dict 가 아닌 본문을 여기 담는다
    if raw not in (None, ""):
        return ("FCM 응답이 계약 밖이다: %r" % (raw,))[:200]
    return _fcm_error_code(parsed) or ("HTTP %s" % http_status)


def _http_status(raw: Any) -> int:
    """HTTP 상태코드. 숫자가 아니면 0(=네트워크가 안 됐다) 으로 본다.

    ⚠ `post_json` 은 테스트·다른 전송 구현이 갈아 끼우는 자리다. 여기로 문자열이 오면
      `200 <= status` 가 TypeError 로 터지고, 그 예외는 전송 스레드에서 나므로 조용하다.
    """
    try:
        return int(raw or 0)
    except Exception:
        return 0


def _is_auth_failure(http_status: int, parsed: Any) -> bool:
    """access token 이 죽었나. 401 이거나 UNAUTHENTICATED 면 재발급해 볼 값어치가 있다."""
    return int(http_status or 0) == 401 or _fcm_error_code(parsed).upper() == "UNAUTHENTICATED"


# ══════════════════════════════════════════════════════════════════════════════
# 본체
# ══════════════════════════════════════════════════════════════════════════════

class MobilePush:
    """기기 등록부 + 웨이크 전송 + 이벤트 구독. 게이트웨이가 들고 다니는 store."""

    def __init__(self, state_dir: Path, cfg: Optional[Dict[str, Any]] = None,
                 http_post: Optional[Callable] = None,
                 cfg_provider: Optional[Callable[[], Dict[str, Any]]] = None):
        self.state_dir = Path(state_dir)
        self.book = TokenBook(self.state_dir / TOKEN_FILE)
        # ⚠ 설정을 **한 번 읽고 마는** 물건이 아니다. 사용자가 서비스 계정을 나중에 넣어도
        #   재시작 전까지 '지정되지 않음'이 뜨던 문제 때문에, 설정을 다시 볼 수 있는 통로를
        #   들고 다닌다(cfg_provider). 없으면 생성 시점의 설정으로 굳는다(테스트용).
        self._cfg_provider = cfg_provider
        self.cfg = dict(cfg or {})
        self.creds, self.reason = _load_credentials(self.cfg, self.state_dir)
        self._cred_fp = _cred_fingerprint(self.cfg, self.state_dir)
        self._cred_checked_at = time.time()
        self._cred_lock = threading.Lock()
        # ⚠ 이 로그는 여기서 **한 번만** 난다. 전송 시점에 남기면 이벤트마다 도배된다.
        if self.creds is None:
            logger.info("FCM 미설정 — 알림을 보내지 않는다 (%s)", self.reason)
        self._post = http_post or post_json

        self._q: "queue.Queue[Optional[Tuple[Dict[str, str], str]]]" = queue.Queue(
            maxsize=MAX_PENDING_WAKES)
        self._worker: Optional[threading.Thread] = None
        self._wlock = threading.Lock()

        self._recent: List[str] = []           # 최근에 깨운 이벤트 id (중복 발행 방어)
        self._recent_lock = threading.Lock()
        self._registry: Any = None
        self._subscribed = False
        self.attach_reason = "아직 이벤트 발행기에 붙지 않았다"

        self.sent = 0
        self.failed = 0
        self.dropped = 0
        self.queue_dropped = 0                 # 큐가 넘쳐 **보내 보지도 못한** 웨이크 수
        self.last_error = ""
        self.last_sent_at = ""

    # ─── 상태 ───────────────────────────────────────────────────────────────
    @property
    def enabled(self) -> bool:
        return self.creds is not None

    @property
    def subscribed(self) -> bool:
        """이벤트 발행기에 붙었나. 이게 False 면 **진짜 이벤트는 폰을 못 깨운다** —
        테스트 웨이크가 가는 것과는 별개다."""
        return self._subscribed

    @property
    def peek_policy(self) -> str:
        """설계서 §7.3 미리보기 정책. 설정이 바뀌면 다음 웨이크부터 곧바로 먹는다."""
        return _peek_policy(self.cfg.get("peek"))

    def refresh_credentials(self, force: bool = False) -> bool:
        """설정·서비스 계정 파일을 **다시 본다.** 바뀌었으면 자격증명을 다시 세운다.

        왜 필요한가: 예전엔 `__init__` 에서 한 번만 읽어서, 사용자가 설정 화면에서 서비스
        계정을 넣어도 앱을 재시작하기 전까지 `/v1/push/status` 가 계속 '지정되지 않음'을
        말했다. 상태를 물어보는 화면이 옛 사실을 말하면 사람은 엉뚱한 곳을 고친다.

        ⚠ 그렇다고 물어볼 때마다 파일을 읽지는 않는다. **지문**(설정값 + 경로 + mtime/크기)만
          비교하고, 그마저 CRED_RECHECK_SEC 에 한 번으로 묶는다. 지문이 그대로면 자격증명 객체를
          손대지 않는다 — 캐시한 access token 이 살아 있어야 하고, 테스트가 끼워 넣은
          가짜 자격증명도 이 규칙 덕에 안 지워진다.
        """
        now = time.time()
        with self._cred_lock:
            if not force and now < self._cred_checked_at + CRED_RECHECK_SEC:
                return False
            self._cred_checked_at = now
            cfg = self.cfg
            if self._cfg_provider is not None:
                try:
                    cfg = dict(self._cfg_provider() or {})
                except Exception:
                    cfg = self.cfg       # 설정을 못 읽었다고 지금 되는 것을 끄지 않는다
            fp = _cred_fingerprint(cfg, self.state_dir)
            if fp == self._cred_fp:
                return False             # 바뀐 게 없다. 디스크를 더 때리지 않는다
            self._cred_fp = fp
            self.cfg = cfg
            was = self.reason
            self.creds, self.reason = _load_credentials(cfg, self.state_dir)
        if self.creds is not None:
            logger.info("FCM 설정이 바뀌어 다시 읽었다 — 이제 보낼 수 있다 (project=%s)",
                        self.creds.project_id)
        elif self.reason != was:
            logger.info("FCM 설정이 바뀌었지만 여전히 보낼 수 없다 (%s)", self.reason)
        return True

    def status(self) -> Dict[str, Any]:
        """⚠ 토큰 값은 절대 넣지 않는다. 개수만."""
        # 상태를 물어보는 순간이 곧 '설정을 방금 고쳤다'는 순간이다 — 여기서 다시 본다.
        self.refresh_credentials()
        # 붙지 못했으면 여기서 한 번 더 시도한다(자기 재시도). 못 붙었다는 사실은 아래
        # subscribed/attach_reason 에 그대로 남아 화면에서 보인다.
        if not self._subscribed:
            self.attach()
        return {
            "enabled": self.enabled,
            "reason": self.reason,
            "tokens": self.book.count(),
            "project": self.creds.project_id if self.creds else "",
            "signer": self.creds.mode if self.creds else "",
            "subscribed": self._subscribed,
            # 구독을 못 했으면 '테스트 웨이크는 가는데 진짜 이벤트는 안 오는' 상태다.
            # 그 사실을 화면이 말할 수 있어야 한다.
            "attach_reason": "" if self._subscribed else self.attach_reason,
            "peek": self.peek_policy,
            "sent": self.sent,
            "failed": self.failed,
            "dropped": self.dropped,
            "queue_dropped": self.queue_dropped,
            "pending": self._q.qsize(),
            "last_error": self.last_error,
            "last_sent_at": self.last_sent_at,
        }

    # ─── 이벤트 연결 ────────────────────────────────────────────────────────
    def attach(self, registry: Any = None) -> bool:
        """이벤트 발행기에 붙는다. 몇 번을 불러도 구독은 한 번만 된다.

        register 시점에 registry 가 아직 안 채워져 있을 수 있어 **지연 조회**로 만들었다.
        게이트웨이가 배선을 끝낸 뒤 인자 없이 한 번 더 부르면 된다.
        """
        if registry is not None:
            self._registry = registry
        if self._subscribed:
            return True
        reg = self._registry
        events = None
        try:
            events = reg.get("events") if hasattr(reg, "get") else None
        except Exception:
            events = None
        if events is None:
            # ⚠ 실패를 조용히 삼키면 '테스트 웨이크는 가는데 진짜 이벤트는 하나도 안 오는'
            #   상태가 화면에 안 보인다. 사유를 남겨 status 가 말하게 한다.
            self.attach_reason = ("이벤트 저장소를 registry 에서 찾지 못했다 — "
                                  "이벤트가 발행돼도 폰을 깨우지 못한다")
            return False
        sub = getattr(events, "subscribe", None)
        if not callable(sub):
            _warn_once("nosub", "이벤트 저장소에 subscribe 가 없다 — 새 이벤트가 폰을 깨우지 못한다")
            self.attach_reason = "이벤트 저장소에 subscribe 가 없다"
            return False
        try:
            sub(self._on_event)
        except Exception as e:
            logger.error("이벤트 구독 실패: %s", e)
            self.attach_reason = "이벤트 구독 실패: %s" % e
            return False
        self._subscribed = True
        self.attach_reason = ""
        logger.info("푸시가 이벤트 발행기에 붙었다 (기기 %d대, 전송 %s)",
                    self.book.count(), "가능" if self.enabled else "불가: " + self.reason)
        return True

    def _on_event(self, *args, **kwargs):
        """발행기 콜백.

        ⚠ 인자 모양을 못 박지 않는다 — 이 계약은 다른 모듈이 정한다. dict 를 하나
          찾아서 그걸 이벤트로 본다. 콜백에서 예외가 새면 **발행기 쪽 루프가 죽는다**.
        """
        try:
            event = None
            for a in list(args) + list(kwargs.values()):
                if isinstance(a, dict) and a.get("id"):
                    event = a
                    break
            if event is None:
                return
            # 이미 읽은 것을 다시 깨울 이유가 없다(발행기가 갱신을 재발행할 수 있다).
            if "unread" in event and not event.get("unread"):
                return
            self.wake(event)
        except Exception as e:
            logger.error("웨이크 처리 실패(무시하고 계속): %s", e, exc_info=True)

    # ─── 보내기 ─────────────────────────────────────────────────────────────
    def wake(self, event: Dict[str, Any]) -> bool:
        """이벤트 하나를 웨이크로 바꿔 **큐에 넣고 즉시 돌아온다**.

        ⚠ 여기서 HTTP 를 기다리면 이벤트를 발행한 쪽(= MIVIS 본체)이 그만큼 멈춘다.
        """
        if not self.enabled:
            # 꺼져 있는 동안 설정이 채워졌을 수 있다 — 여기서 한 번 다시 본다(초 단위로
            # 묶여 있어 비싸지 않다). 되면 이 이벤트부터 곧바로 나간다.
            self.refresh_credentials()
            if not self.enabled:
                return False                 # 사유는 생성 시점에 이미 한 번 남겼다
        try:
            data = wake_payload(event)
        except PushPayloadError as e:
            logger.warning("웨이크를 만들 수 없다 — %s", e)
            return False
        self._apply_peek_policy(data)
        if self._seen_recently(data["id"]):
            return False
        try:
            self._q.put_nowait((data, _priority(data["cat"])))
        except queue.Full:
            # ⚠ 중복 표시는 **큐에 들어간 뒤에** 남긴다. 예전엔 넣기 전에 남겨서, 큐가 넘쳐
            #   버려진 웨이크의 id 가 _recent 에 박혔다. 그러면 발행기가 같은 이벤트를 다시
            #   발행해도 '중복'으로 걸러져 그 알림은 **영구 유실**됐다 — 큐가 뚫린 뒤에도
            #   영영 안 온다. 순서를 뒤집는 한 줄이 조용한 유실을 만들었다.
            self.queue_dropped += 1
            if self.queue_dropped in (1, 10, 100):
                logger.warning("웨이크 큐 적체로 폐기(누적 %d건) — FCM 이 응답하지 않는다",
                               self.queue_dropped)
            return False
        self._remember(data["id"])
        self._ensure_worker()
        return True

    def _seen_recently(self, event_id: str) -> bool:
        """이미 깨운 이벤트인가. **표시는 하지 않는다**(넣는 데 성공해야 표시한다).

        ⚠ 확인과 표시 사이에 아주 짧은 틈이 있다 — 같은 이벤트가 그 순간에 두 번 발행되면
          폰이 두 번 울 수 있다. 알면서 그쪽을 골랐다: 한 번 더 우는 것보다 **영영 안 오는
          것**이 훨씬 나쁘다(예전 순서가 딱 그 고장이었다).
        """
        with self._recent_lock:
            return event_id in self._recent

    def _remember(self, event_id: str):
        """같은 이벤트가 두 번 발행돼도 폰은 한 번만 운다.

        ⚠ 큐에 **실제로 들어간 뒤** 부른다. 순서를 바꾸면 버려진 웨이크가 재발행조차
          안 되는 영구 유실이 된다(위 queue.Full 주석 참고).
        """
        with self._recent_lock:
            if event_id in self._recent:
                return
            self._recent.append(event_id)
            if len(self._recent) > RECENT_IDS:
                del self._recent[:-RECENT_IDS]

    def _apply_peek_policy(self, data: Dict[str, str]):
        """미리보기 정책(설계서 §7.3)을 페이로드에 적용한다.

        `끔` 이면 peek 키 자체를 **뺀다.** 폰에서 감추는 것으로는 늦다 — 그 문자열은 이미
        Google 을 지나간 뒤다. 나머지 둘은 라벨을 싣고 표시 여부는 폰이 정한다
        (`연결됐을 때만` 은 그릴 때의 연결 상태로 판정해야 하는데, 그 순간을 아는 쪽은
        폰뿐이다 — 서버가 웨이크를 만들 때의 상태로 미리 정하면 틀린다).
        """
        if self.peek_policy == PEEK_POLICY_OFF:
            data.pop("peek", None)

    def send_now(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """지금, 이 스레드에서 보낸다. 진단용(`/v1/push/test`)이라 결과를 기다린다."""
        data = wake_payload(event)
        # 진단 웨이크도 **진짜 웨이크와 똑같이** 생겨야 한다. peek 정책만 빼놓고 보내면
        # "테스트는 되는데 실제는 다르게 나가는" 상태가 되어 진단의 값어치가 사라진다.
        self._apply_peek_policy(data)
        return self._send_all(data, _priority(data["cat"]))

    def test_wake(self) -> Dict[str, Any]:
        """설정 화면의 '알림이 왜 안 오지' 버튼. 중복 방어에 걸리지 않게 id 를 매번 바꾼다."""
        return self.send_now({
            "id": "test-%d" % int(time.time()),
            "cat": "시스템",
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "peek": PEEK_TEST,
        })

    # ─── 내부 ───────────────────────────────────────────────────────────────
    def _ensure_worker(self):
        with self._wlock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._loop, name="mobile-push", daemon=True)
            self._worker.start()

    def _loop(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            data, prio = item
            try:
                self._send_all(data, prio)
            except Exception as e:
                # ⚠ 여기서 예외가 새면 스레드가 죽고 그 뒤로 알림이 **영영** 안 간다.
                #   조용한 고장이라 몇 주 뒤에나 알아챈다. 전부 삼키고 로그로 남긴다.
                logger.error("웨이크 전송 중 예외(계속 돈다): %s", e, exc_info=True)

    def _reauth(self) -> str:
        """access token 캐시를 버리고 한 번 다시 발급받는다. 실패하면 빈 문자열.

        ⚠ 여기서 예외를 올리면 남은 기기들이 이번 웨이크를 통째로 못 받는다. 실패는
          사유로 남기고 원래 실패 처리로 흘려보낸다.
        """
        creds = self.creds
        if creds is None:
            return ""
        inv = getattr(creds, "invalidate", None)   # 테스트가 끼우는 가짜에는 없을 수 있다
        if callable(inv):
            try:
                inv()
            except Exception as e:
                logger.warning("access token 캐시를 버리지 못했다: %s", e)
        try:
            return str(creds.access_token() or "")
        except Exception as e:
            self.last_error = "access token 재발급 실패: %s" % e
            logger.error("FCM 이 401 을 줘서 재발급을 시도했지만 실패했다: %s", e)
            return ""

    def stop(self):
        """워커를 세운다(테스트·종료용). 데몬이라 안 불러도 앱 종료는 막지 않는다."""
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass

    def _send_all(self, data: Dict[str, str], priority: str) -> Dict[str, Any]:
        _assert_wake_only(data)              # 마지막 문. 여기까지 왔어도 다시 본다
        # 자격증명이 먼저다 — 기기가 없는 것보다 못 보내는 것이 더 깊은 원인이다.
        if not self.enabled:
            return {"ok": False, "error": self.reason, "sent": 0, "failed": 0, "dropped": 0}
        tokens = self.book.tokens()
        if not tokens:
            return {"ok": False, "error": "등록된 기기가 없다", "sent": 0, "failed": 0, "dropped": 0}

        try:
            bearer = self.creds.access_token()
        except PushError as e:
            self.last_error = str(e)
            self.failed += len(tokens)
            logger.error("웨이크 전송 실패 — %s", e)
            return {"ok": False, "error": str(e), "sent": 0, "failed": len(tokens), "dropped": 0}

        url = FCM_SEND_URL % self.creds.project_id
        headers = {"Authorization": "Bearer " + bearer}
        sent = failed = dropped = 0
        first_error = ""
        reauthed = False                 # ⚠ 전송 한 번에 재발급도 한 번. 무한 재시도 금지

        for tok in tokens:
            body = _message(tok, data, priority)
            status, parsed = self._post(url, headers, body)
            status = _http_status(status)
            if _is_auth_failure(status, parsed) and not reauthed:
                # ⚠ 401 을 받고도 캐시를 안 버리면, 만료 시각을 믿는 동안(최대 한 시간)
                #   모든 웨이크가 같은 죽은 토큰으로 나가 **전부** 실패한다. 서버 시계가
                #   어긋났거나 구글이 토큰을 미리 폐기하면 만료 전에도 이렇게 된다.
                #   그래서 캐시를 버리고 **딱 한 번** 재발급해 다시 보낸다.
                reauthed = True
                fresh = self._reauth()
                if fresh:
                    headers = {"Authorization": "Bearer " + fresh}
                    status, parsed = self._post(url, headers, body)
                    status = _http_status(status)
            if 200 <= status < 300:
                sent += 1
                continue
            failed += 1
            code = _fcm_error_code(parsed)
            # ⚠ 여기서 응답 모양을 가정하면 안 된다. `{"error": "..."}` 처럼 error 가
            #   문자열인 응답에 `.get("message")` 를 부르다 AttributeError 가 났고,
            #   그 예외가 /v1/push/test 를 502+사유가 아니라 **500** 으로 만들었다.
            msg = _fcm_error_message(parsed, status)
            first_error = first_error or msg
            # ⚠ 죽은 토큰만 지운다. status 0(네트워크 없음)이나 5xx 는 **지금** 안 되는
            #   것이지 기기가 사라진 게 아니다 — 지하철에서 끊긴 걸로 폰을 지우면 안 된다.
            if code in ("UNREGISTERED", "NOT_FOUND") or (status == 404 and not code):
                if self.book.drop(tok, code or "NOT_FOUND"):
                    dropped += 1

        self.sent += sent
        self.failed += failed
        self.dropped += dropped
        if sent:
            self.last_sent_at = datetime.now().astimezone().isoformat(timespec="seconds")
        if first_error:
            self.last_error = first_error
            logger.warning("웨이크 전송 실패 %d건(성공 %d건, 토큰 삭제 %d건): %s",
                           failed, sent, dropped, first_error)
        return {"ok": sent > 0, "sent": sent, "failed": failed, "dropped": dropped,
                "error": "" if sent else (first_error or "보내지 못했다")}


def _message(token: str, data: Dict[str, str], priority: str) -> Dict[str, Any]:
    """FCM HTTP v1 메시지 한 통.

    ⚠ `notification` 블록을 만들지 마라. 그걸 넣는 순간 제목·본문이 페이로드에 실리고
      (그래야 구글이 대신 그려 준다) 이 모듈의 존재 이유가 사라진다. **data 전용**이다.

    ⚠ `collapse_key` 를 넣지 마라. 예전에 설계서 F-6 의 '채널마다 group key'를 이걸로
      구현해 뒀었는데 **다른 물건이다.**
        · F-6 의 group key = 폰이 알림을 묶는 방식(Android `setGroup`). 폰의 몫이다.
        · FCM 의 collapse_key = **미전달 메시지 대체.** 폰이 Doze 거나 오프라인인 동안
          같은 키의 메시지는 마지막 한 건만 남고 구글이 나머지를 버린다.
      웨이크에는 id 하나뿐이라, 버려진 웨이크의 이벤트는 폰이 **존재 자체를 모른다.**
      밤새 쌓인 작업 알림 다섯 건이 아침에 한 건으로 줄어 있고, 나머지 넷은 폰이 인출을
      시도조차 안 한다. 묶는 일은 폰에서 하고, 서버는 전부 보낸다.
    """
    return {
        "message": {
            "token": token,
            "data": dict(data),
            "android": {
                "priority": priority,
                "ttl": "%ds" % WAKE_TTL_SEC,
            },
        }
    }


# ══════════════════════════════════════════════════════════════════════════════
# 라우트
# ══════════════════════════════════════════════════════════════════════════════

async def _body(request: Request) -> Dict[str, Any]:
    try:
        parsed = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="bad json")
    return parsed if isinstance(parsed, dict) else {}


def register(api, deps):
    """게이트웨이에 푸시 라우트를 붙이고 store 를 돌려준다."""
    def _cfg() -> Dict[str, Any]:
        """설정을 **호출 시점에** 꺼낸다 — 사용자가 설정 화면에서 서비스 계정을 넣었을 때
        재시작 없이 먹으려면 이 함수가 필요하다(store.refresh_credentials 가 부른다)."""
        try:
            mobile = _as_dict(_as_dict(getattr(deps.app, "config", None)).get("mobile"))
            return dict(_as_dict(mobile.get("fcm")))
        except Exception:
            return {}

    store = MobilePush(deps.state_dir(), _cfg(), cfg_provider=_cfg)

    @api.post("/v1/push/register")
    async def push_register(request: Request):
        """폰이 자기 FCM 토큰을 맡긴다. 앱을 켤 때마다 불러도 된다(갱신만 된다)."""
        deps.auth(request)
        body = await _body(request)
        token = str(body.get("token") or "").strip()
        if not token:
            raise HTTPException(status_code=400, detail="token 이 없다")
        try:
            fresh = store.book.add(token, str(body.get("platform") or "android"))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except PushStoreError as e:
            # ⚠ 여기서 200 을 답하면 폰은 등록에 성공했다고 믿는다. 그런데 파일이 없으니
            #   재시작하면 등록 기기 0대 — **알림이 영영 안 온다.** 등록은 '다음에도 유효한
            #   약속'이라 저장 실패는 곧 등록 실패다. 폰이 다시 시도할 수 있게 5xx 로 답한다.
            logger.error("푸시 등록을 저장하지 못했다 — 폰에 실패로 답한다: %s", e)
            raise HTTPException(status_code=500, detail=str(e))
        logger.info("푸시 기기 %s (총 %d대)", "등록" if fresh else "갱신", store.book.count())
        # 등록했는데 못 보내는 상태라면 **지금** 말해 준다. 나중에 '알림이 왜 안 와'가 된다.
        return {"ok": True, "new": fresh, "tokens": store.book.count(),
                "enabled": store.enabled, "reason": store.reason}

    @api.post("/v1/push/unregister")
    async def push_unregister(request: Request):
        deps.auth(request)
        body = await _body(request)
        token = str(body.get("token") or "").strip()
        if not token:
            raise HTTPException(status_code=400, detail="token 이 없다")
        try:
            gone = store.book.remove(token)
        except PushStoreError as e:
            # 해제도 마찬가지다 — 파일에 안 남으면 재시작하면서 되살아나고, 폰은 지웠다고
            # 믿는데 알림이 계속 온다. 조용히 되살아나느니 실패를 말한다.
            logger.error("푸시 등록 해제를 저장하지 못했다: %s", e)
            raise HTTPException(status_code=500, detail=str(e))
        return {"ok": True, "removed": gone, "tokens": store.book.count()}

    @api.get("/v1/push/status")
    async def push_status(request: Request):
        """왜 알림이 안 오는지 화면에서 찾을 수 있게. ⚠ 토큰 값은 안 나간다(개수만)."""
        deps.auth(request)
        return {"ok": True, **store.status()}

    # ⚠ async 가 아니다 — 안에서 HTTP 왕복을 기다린다. async 로 두면 그동안 게이트웨이
    #   이벤트 루프가 통째로 멈춘다(통화 SSE 까지 함께 멎는다). sync 함수는 FastAPI 가
    #   스레드풀에서 돌린다.
    @api.post("/v1/push/test")
    def push_test(request: Request):
        """설정 화면의 '알림이 왜 안 오지' 버튼. 결과를 **기다렸다가** 사실대로 답한다."""
        deps.auth(request)
        # 설정을 방금 고쳤을 수 있다. 이 버튼을 누르는 순간이 바로 그 순간이다.
        store.refresh_credentials()
        if not store.enabled:
            raise HTTPException(status_code=503, detail=store.reason or "FCM 미설정")
        if store.book.count() == 0:
            raise HTTPException(status_code=503,
                                detail="등록된 기기가 없다 — 폰에서 /v1/push/register 를 먼저 불러야 한다")
        # ⚠ 구독을 못 한 상태에서 `ok` 만 답하면 이 버튼이 거짓을 말한다. 테스트 웨이크는
        #   가는데(여기서 직접 보내니까) 진짜 이벤트는 하나도 안 오는 상태가 그렇다.
        #   여기서 한 번 더 붙어 보고(자기 재시도), 그래도 못 붙었으면 그 사실을 답에 싣는다.
        if not store.subscribed:
            store.attach()
        res = store.test_wake()
        if not res.get("ok"):
            raise HTTPException(status_code=502, detail=res.get("error") or "보내지 못했다")
        out = {"ok": True, **res, "subscribed": store.subscribed}
        if not store.subscribed:
            out["warning"] = ("테스트 웨이크는 나갔지만 이벤트 발행기에 붙지 못했다 — "
                              "실제 활동 이벤트는 폰을 깨우지 못한다 (%s)" % store.attach_reason)
        return out

    try:
        deps.registry["push"] = store
    except Exception:
        pass
    # 지금 붙으면 좋고, 아직 이벤트 모듈이 없으면 게이트웨이가 attach() 를 한 번 더 부른다.
    store.attach(deps.registry)
    return store
