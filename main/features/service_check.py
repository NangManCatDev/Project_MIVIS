"""
main/features/service_check.py — 시작 점검: 바깥 서비스·자격증명이 **지금 실제로** 되는가.

왜 필요한가. MIVIS 는 바깥에 기대는 것이 많다(Claude 구독·OpenAI·구글·카카오·TTS 서버·폰 푸시).
그런데 실패가 거의 다 로그에만 남았다 — 실측(2026-10-27): OpenAI 크레딧이 바닥나 PDF 공부·긴 문서
검색이 조용히 꺼져 있었고, 구글 캘린더 토큰이 만료돼(invalid_grant) 일정 알림이 없었는데 화면은
아무 말이 없었다. 매일 쓰는 도구는 '켜면 늘 되는 것'이 전부라, 안 되는 것은 **켤 때 말해야** 한다.

규칙
  · 점검은 읽기만 한다. 로그인 창을 띄우거나 설정을 고치지 않는다(고치는 길은 fix 로 안내).
  · 돈·사용량을 쓰지 않는다 — Claude 는 계정 정보만 보고 닫고(모델 호출 없음), OpenAI 는
    임베딩 한 번(1토큰, 사실상 0원)으로 키·크레딧을 함께 본다.
  · 한 항목이 느리거나 죽어도 나머지는 끝난다(항목별 시간 제한).
  · 비밀 값(키·토큰·이메일)은 결과에 넣지 않는다.

상태: ok(된다) · warn(되긴 하는데 일부가 빠짐) · err(안 된다 — 고쳐야 함) · off(안 쓰기로 함)

run_checks(app) → {"at", "items": [{key, label, state, detail, fix, action}], "problems"}
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CHECK_TIMEOUT = 25.0          # 항목 하나의 상한(Claude 세션 열기가 가장 느리다 — 실측 2~5초)
_cache: Dict[str, Any] = {"at": 0.0, "result": None}
CACHE_SEC = 60.0              # 같은 1분 안의 재요청(설정 화면 + AI 도구)은 다시 두드리지 않는다

Result = Tuple[str, str, str]   # (state, detail, fix)


def _cfg(app, section: str) -> Dict[str, Any]:
    c = getattr(app, "config", None) or {}
    v = c.get(section) if isinstance(c, dict) else None
    return v if isinstance(v, dict) else {}


# ── 개별 점검 ────────────────────────────────────────────────────────────────

def check_llm(app) -> Result:
    llm = _cfg(app, "llm")
    provider = str(llm.get("provider") or "openai")
    client = getattr(app, "llm_client", None)
    if client is None:
        if provider != "claude_code" and not llm.get("api_key"):
            return "err", "API 키가 없어 대화 AI 가 꺼져 있습니다", "설정 → LLM 에서 키를 넣거나 claude_code(구독)로 바꾸세요"
        return "err", "대화 AI 가 초기화되지 않았습니다(%s)" % provider, "mivis.log 의 LLM 초기화 오류를 확인하세요"
    if provider == "claude_code":
        st = client.account_status() if hasattr(client, "account_status") else {"ok": False, "error": "확인 불가"}
        if st.get("ok"):
            return "ok", "Claude 구독 로그인(%s)" % (st.get("subscription") or "확인됨"), ""
        fix = ("이 PC 에서 터미널로 claude 를 실행해 /login 으로 **본인 구독 계정**에 로그인하세요"
               if st.get("auth") else "네트워크와 Claude Code 설치(claude-agent-sdk)를 확인하세요")
        # 사유의 머리만 첫 줄에 — 끝에 붙는 stderr 꼬리는 켤 때마다 달라 '같은 문제'를 다른 문제로 만들었다(아래 서명).
        err = str(st.get("error", ""))
        head, _, tail = err.partition(" — ")
        return "err", "Claude 구독을 쓸 수 없습니다 — %s" % head + ("\n" + tail if tail else ""), fix
    if provider == "openai":
        state, detail, fix = _probe_openai(str(llm.get("api_key") or ""))
        return state, ("OpenAI(%s) — %s" % (llm.get("model") or "gpt-4o", detail)), fix
    return "ok", "%s 키 있음(호출은 첫 대화 때 확인)" % provider, ""


def _openai_key(app) -> str:
    """OpenAI 전용 기능(임베딩·OCR)이 쓰는 키 — pdf_study._api_key 와 같은 규칙.
    Anthropic 키(sk-ant-)는 OpenAI 에 못 쓴다."""
    key = str(_cfg(app, "llm").get("api_key") or "").strip()
    if not key or key.startswith("sk-ant-"):
        key = str(os.getenv("OPENAI_API_KEY") or "").strip()
    return key


def _probe_openai(key: str) -> Result:
    if not key:
        return "err", "OpenAI 키가 없습니다", "설정 → LLM 에 OpenAI 키를 넣으세요"
    try:
        from openai import OpenAI
        OpenAI(api_key=key, timeout=12, max_retries=0).embeddings.create(
            model="text-embedding-3-small", input="ping")
        return "ok", "키·크레딧 정상", ""
    except Exception as e:
        from ..llm.llm_client import _is_quota_exhausted
        name = type(e).__name__
        if _is_quota_exhausted(e):
            return ("err", "크레딧(사용 한도)이 바닥났습니다",
                    "platform.openai.com → Billing 에서 크레딧을 충전하세요")
        if name in ("AuthenticationError", "PermissionDeniedError"):
            return "err", "키가 거부됐습니다(%s)" % name, "설정 → LLM 의 OpenAI 키를 새로 발급해 바꾸세요"
        if name == "RateLimitError":
            return "warn", "분당 한도에 걸렸습니다(잠시 뒤 풀림)", ""
        return "warn", "확인하지 못했습니다(%s)" % name, "인터넷 연결을 확인하세요"


def check_openai_features(app) -> Result:
    """대화 AI 가 Claude 여도 PDF 공부(임베딩·OCR)와 긴 문서 의미 검색은 OpenAI 로 돈다."""
    key = _openai_key(app)
    if not key:
        return ("warn", "OpenAI 키가 없어 PDF 공부·긴 문서 의미 검색이 꺼져 있습니다(긴 문서는 낱말 검색으로 읽음)",
                "쓰려면 설정 → LLM 에 OpenAI 키를 넣으세요(대화 AI 는 그대로 둬도 됩니다)")
    state, detail, fix = _probe_openai(key)
    if state == "ok":
        return "ok", "PDF 공부·문서 의미 검색 사용 가능", ""
    return state, "PDF 공부·긴 문서 의미 검색 — " + detail + "(긴 문서는 낱말 검색으로 대신 읽음)", fix


def check_google(app) -> Result:
    cal = _cfg(app, "calendar")
    getter = getattr(app, "_google", None)
    if getter is None:
        return "off", "구글 연결 기능 없음", ""
    try:
        g = getter()
        st = g.status()
    except Exception as e:
        return "err", "상태를 읽지 못했습니다(%s)" % type(e).__name__, ""
    wanted = bool(cal.get("enabled") or cal.get("enabled_by_user"))
    if st.get("connected"):
        svc = getattr(app, "calendar_service", None)
        if wanted and svc is None:
            return ("warn", "로그인은 됐는데 캘린더가 아직 붙지 않았습니다",
                    "설정을 한 번 저장하거나 MIVIS 를 다시 켜면 붙습니다")
        return "ok", "연결됨(일정·할 일)", ""
    if not st.get("has_client"):
        if wanted:
            return ("err", "credentials.json 이 없습니다",
                    "Google Cloud 콘솔에서 '데스크톱 앱' OAuth 클라이언트를 받아 %s 에 두세요"
                    % st.get("client_hint", "상태 폴더"))
        return "off", "연결 안 함", ""
    chk = {}
    try:
        chk = g.check_client(timeout=6)
    except Exception:
        pass
    if chk and not chk.get("alive", True):
        return "err", chk.get("reason", "OAuth 클라이언트를 쓸 수 없습니다"), "credentials.json 을 새로 받아 바꾸세요"
    why = st.get("error") or ("로그인 기록이 없습니다" if not wanted else "로그인이 필요합니다")
    if not wanted and not st.get("error"):
        return "off", "연결 안 함(할 일 패널의 'Google 연결'로 켤 수 있음)", ""
    return "err", why, "할 일 패널(또는 여기)의 'Google 연결'을 눌러 다시 로그인하세요"


def check_kakao(app) -> Result:
    k = _cfg(app, "kakao")
    if not k.get("enabled"):
        return "off", "길찾기 꺼짐", ""
    key = str(k.get("rest_api_key") or "").strip()
    if not key:
        return "err", "카카오 REST 키가 없습니다", "설정 → 길찾기에 REST API 키를 넣으세요"
    try:
        import requests
        r = requests.get("https://dapi.kakao.com/v2/local/search/keyword.json",
                         params={"query": "서울역", "size": 1},
                         headers={"Authorization": "KakaoAK " + key}, timeout=8)
    except Exception as e:
        return "warn", "확인하지 못했습니다(%s)" % type(e).__name__, "인터넷 연결을 확인하세요"
    if r.status_code == 200:
        return "ok", "키 정상", ""
    if r.status_code in (401, 403):
        return ("err", "키가 거부됐습니다(%d)" % r.status_code,
                "developers.kakao.com 에서 REST 키와 '카카오맵' 사용 설정을 확인하세요")
    if r.status_code == 429:
        return "warn", "오늘 호출 한도를 넘었습니다", ""
    return "warn", "응답 %d" % r.status_code, ""


def check_tts(app) -> Result:
    t = _cfg(app, "tts")
    if not t.get("enabled"):
        return "off", "음성 출력 꺼짐", ""
    vs = getattr(app, "voice_synthesis", None)
    if vs is None:
        return "err", "음성 출력이 초기화되지 않았습니다", "mivis.log 의 TTS 초기화 오류를 확인하세요"
    base = ""
    try:
        base = vs._api_base()
    except Exception:
        base = str(t.get("api_url") or "").rstrip("/")
    if not base:
        return "err", "TTS 서버 주소(api_url)가 없습니다", "설정 → 캐릭터 → 고급에서 서버 주소를 넣으세요"
    try:
        with urllib.request.urlopen(base + "/health", timeout=4) as r:
            if r.status == 200:
                return "ok", "TTS 서버 응답(%s)" % base, ""
    except Exception as e:
        return ("err", "TTS 서버가 응답하지 않습니다(%s) — 답은 글로만 나옵니다" % base,
                "TTS 서버(Style-Bert-VITS2)를 켜거나 api_url 을 확인하세요")
    return "err", "TTS 서버 응답 이상", ""


def check_stt(app) -> Result:
    v = _cfg(app, "voice")
    if not v.get("enabled", True):
        return "off", "음성 인식 꺼짐", ""
    vr = getattr(app, "voice_recognition", None)
    if vr is None:
        return "err", "음성 인식이 초기화되지 않았습니다", "마이크 연결과 mivis.log 를 확인하세요"
    return "ok", "준비됨(%s, 구글 웹 음성 인식 — 인터넷 필요)" % v.get("language", "ko-KR"), ""


def check_weather(app) -> Result:
    fn = getattr(app, "_weather", None)
    if fn is None:
        return "off", "날씨 기능 없음", ""
    w = fn() or {}
    if w.get("ok"):
        return "ok", "%s 날씨 수신" % (w.get("place") or "현재 위치"), ""
    return ("warn", w.get("reason") or "날씨를 가져오지 못했습니다",
            "인터넷 연결 또는 설정 → 위치의 기본 위치를 확인하세요")


def check_mobile(app) -> Result:
    m = _cfg(app, "mobile")
    if not m.get("enabled"):
        return "off", "폰 연결 꺼짐", ""
    fn = getattr(app, "_mobile_status", None)
    st = fn() if fn else {}
    if not st.get("running"):
        return "err", st.get("reason") or "전화 채널이 떠 있지 않습니다", "설정 → 폰 연결 카드의 진단을 보세요"
    fcm = (m.get("fcm") or {}).get("service_account") if isinstance(m.get("fcm"), dict) else ""
    if not fcm:
        return ("warn", "폰 연결은 되지만 푸시 알림이 꺼져 있습니다(앱을 열어 둔 동안만 알림)",
                "Firebase 서비스 계정 키를 mobile.fcm.service_account 에 지정하세요")
    return "ok", "폰 연결·푸시 준비됨", ""


def check_scheduler(app) -> Result:
    sch = getattr(app, "task_scheduler", None)
    if sch is None:
        return "off", "예약 작업 없음", ""
    try:
        tasks = sch.list()
    except Exception as e:
        return "warn", "목록을 읽지 못했습니다(%s)" % type(e).__name__, ""
    if not tasks:
        return "ok", "예약된 작업 없음", ""
    failed = [t for t in tasks if str(t.get("last_result") or "").startswith("실패")
              or "건너뜀" in str(t.get("last_result") or "")]
    if failed:
        t = failed[0]
        # 마지막 결과 글은 둘째 줄에 — 실행마다 바뀌어 서명(첫 줄)에 넣으면 같은 고장도 매번 다시 알렸다.
        return ("warn", "예약 %d개 중 %d개가 최근에 실패 — '%s'\n%s"
                % (len(tasks), len(failed), t.get("title", ""), str(t.get("last_result"))[:80]),
                "대화로 '예약 작업 보여줘' 하거나 그 작업을 지금 다시 돌려 보세요")
    return "ok", "예약 %d개 정상" % len(tasks), ""


CHECKS: List[Tuple[str, str, Callable[[Any], Result], str]] = [
    # (key, 이름, 함수, 화면 버튼 action)
    ("llm", "대화 AI", check_llm, ""),
    ("openai", "PDF 공부·문서 검색(OpenAI)", check_openai_features, ""),
    ("google", "구글 캘린더·할 일", check_google, "google_connect"),
    ("tts", "음성 출력(TTS 서버)", check_tts, ""),
    ("stt", "음성 인식", check_stt, ""),
    ("weather", "날씨·인터넷", check_weather, ""),
    ("kakao", "길찾기(카카오)", check_kakao, ""),
    ("mobile", "폰 연결·푸시", check_mobile, ""),
    ("scheduler", "예약 작업", check_scheduler, ""),
]


def run_checks(app, use_cache: bool = True) -> Dict[str, Any]:
    now = time.time()
    if use_cache and _cache["result"] is not None and now - _cache["at"] < CACHE_SEC:
        return _cache["result"]
    items: List[Dict[str, Any]] = []
    # ⚠ with 블록을 쓰지 않는다 — 빠져나올 때 shutdown(wait=True) 가 늦은 항목을 끝까지 기다려
    #   항목별 시간 제한이 무의미해진다. 늦은 항목은 기다리지 않는다(각자 자기 시간 제한으로 끝난다).
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=len(CHECKS), thread_name_prefix="svc-check")
    futs = [(key, label, action, ex.submit(fn, app)) for key, label, fn, action in CHECKS]
    deadline = time.monotonic() + CHECK_TIMEOUT
    for key, label, action, fut in futs:
        try:
            state, detail, fix = fut.result(timeout=max(0.1, deadline - time.monotonic()))
        except concurrent.futures.TimeoutError:
            state, detail, fix = "warn", "%d초 안에 확인하지 못했습니다" % int(CHECK_TIMEOUT), ""
        except Exception as e:
            logger.warning("[점검] %s 실패: %s", key, e, exc_info=True)
            state, detail, fix = "warn", "점검 중 오류(%s)" % type(e).__name__, ""
        items.append({"key": key, "label": label, "state": state, "detail": detail,
                      "fix": fix, "action": action if state in ("err", "warn") else ""})
    ex.shutdown(wait=False, cancel_futures=True)
    result = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": items,
              "problems": sum(1 for i in items if i["state"] in ("err", "warn"))}
    _cache.update(at=now, result=result)
    logger.info("[점검] %s", ", ".join("%s=%s" % (i["key"], i["state"]) for i in items))
    return result


def problem_signature(result: Dict[str, Any]) -> str:
    """'같은 문제'인지 — 매번 켤 때마다 같은 잔소리를 하지 않으려고. 상태와 내용(첫 줄)이 같으면 같다.

    detail 의 둘째 줄부터는 켤 때마다 바뀌는 덧붙임(예약 작업의 마지막 결과, stderr 끝줄)이라 서명에서 뺀다.
    """
    probs = sorted("%s:%s:%s" % (i["key"], i["state"], str(i["detail"]).split("\n", 1)[0])
                   for i in result.get("items", []) if i["state"] in ("err", "warn"))
    return json.dumps(probs, ensure_ascii=False)


def summary_text(result: Dict[str, Any], only_problems: bool = True) -> str:
    """대화창·AI 도구용 글. only_problems 면 err/warn 만."""
    mark = {"ok": "✅", "warn": "⚠️", "err": "❌", "off": "⏸"}
    lines = []
    for i in result.get("items", []):
        if only_problems and i["state"] not in ("err", "warn"):
            continue
        s = "%s %s — %s" % (mark.get(i["state"], "•"), i["label"], str(i["detail"]).replace("\n", "\n   "))
        if i.get("fix"):
            s += "\n   → " + i["fix"]
        lines.append(s)
    return "\n".join(lines)
