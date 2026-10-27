# -*- coding: utf-8 -*-
"""모바일 게이트웨이 — 폰이 MIVIS 로 들어오는 **유일한** 입구.

왜 8137 을 재사용하지 않는가
----------------------------
렌더러용 WS(ws_gui, 127.0.0.1:8137)는 `settings_get_config` 로 **config 전체 = 평문
API 키**를 돌려준다. 그건 "같은 PC 의 신뢰된 렌더러"라는 전제 위에 세워진 계약이고,
폰이 그 소켓에 붙는 순간 그 전제가 깨진다. 그래서 여기는 별도 앱·별도 포트·별도
토큰이며, `_WS_RETURN` 을 한 줄도 재사용하지 않는다. 여기서 나가는 것은 통화에
필요한 것뿐이다.

어떻게 닿는가
-------------
Tailscale 을 전제한다. 폰과 PC 가 같은 tailnet 에 있으면 100.x 주소로 직결되고,
포트포워딩도 공개 URL 도 필요 없다. 기기 인증은 Tailscale 이 하고, 이 토큰은 같은
tailnet 안의 다른 기기에 대한 두 번째 자물쇠다.

PC 가 꺼져 있으면 이 입구도 없다. 그건 고장이 아니라 설계다 — PC 가 본체다.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, Optional

# ⚠ 모듈 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 해석한다.
# 함수 안에서 import 하면 `Request` 를 못 찾아 경로 인자를 쿼리 파라미터로 오인하고,
# 모든 엔드포인트가 422 로 죽는다(실측).
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8138
# 토큰 최소 길이. 짧은 토큰은 없느니만 못한 안심을 준다.
MIN_TOKEN_LEN = 24
# 업로드 상한 — 통화 한 turn 의 음성. 이보다 크면 PTT 가 아니라 뭔가 잘못된 것이다.
MAX_AUDIO_BYTES = 8 * 1024 * 1024
# 16kHz 16-bit 모노 기준 100ms. 이보다 짧으면 버튼이 스친 것이지 발화가 아니다.
MIN_LISTEN_BYTES = 16000 * 2 // 10
# SSE 가 조용할 때 주석 한 줄을 보내는 간격(초). 중간 프록시·모바일 NAT 가 유휴 연결을
# 끊는 걸 막는다.
SSE_KEEPALIVE_SEC = 15.0


def _wav(pcm: bytes, sample_rate: int) -> bytes:
    """원본 PCM 에 WAV 머리를 씌운다.

    저장본을 헤더 없는 PCM 으로 두면 나중에 아무 재생기도 못 연다 — 통화 말풍선의
    '원본 듣기' 가 그 순간 쓸모없어진다. 44바이트 값을 치르고 어디서든 열리게 둔다.
    """
    import io as _io
    import wave as _wave
    buf = _io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(pcm)
    return buf.getvalue()


def _cfg(app) -> Dict[str, Any]:
    try:
        return dict((app.config or {}).get("mobile") or {})
    except Exception:
        return {}


def _firewall_state(port: int) -> Dict[str, Any]:
    """Windows 방화벽이 이 포트로 들어오는 것을 막고 있는가.

    실제로 몇 시간을 먹은 함정이다. Tailscale 어댑터는 보통 **개인(Private)** 프로필인데,
    방화벽 팝업에서 한 번 '차단'을 누르면 그 실행 파일에 Query User Block 규칙이 남는다.
    Block 은 Allow 보다 우선해서, 그 뒤로 무엇을 허용해도 폰은 계속 "PC 에 닿지 않음"만
    본다. 규칙은 방화벽 창을 열어야 보이고, 사람은 거기를 안 본다.

    `state`: allowed / blocked / unknown.
    **모르면 unknown 이다** — 확인 못 한 것을 '괜찮음'으로 적으면 진짜 원인을 가린다.
    """
    out: Dict[str, Any] = {"state": "unknown", "detail": "", "blocked_rules": 0}
    if os.name != "nt":
        out["detail"] = "Windows 가 아니라 확인하지 않음"
        return out
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        out["detail"] = "powershell 을 찾지 못함"
        return out
    exe = os.path.abspath(sys.executable)
    # 지금 이 프로세스의 실행 파일에 대한 인바운드 규칙만 본다 — 방화벽은 이미지 경로로
    # 매칭하므로, venv python 과 시스템 python 은 서로 **다른 프로그램**이다.
    # ⚠ **프로그램으로 먼저 거른다.** 전체 규칙을 훑고 각각에 Get-NetFirewallApplicationFilter
    #   를 거는 형태는 이 PC 에서 8초를 넘겨 타임아웃이었다. 아래는 1.2초다(실측).
    script = (
        "$e='%s';"
        "$r=Get-NetFirewallApplicationFilter -Program $e -ErrorAction SilentlyContinue|"
        "Get-NetFirewallRule -ErrorAction SilentlyContinue|"
        "Where-Object{$_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound'};"
        "$b=@($r|Where-Object Action -eq 'Block').Count;"
        "$a=@($r|Where-Object Action -eq 'Allow').Count;"
        "Write-Output \"$b|$a\""
    ) % exe.replace("'", "''")
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (proc.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        blocked, allowed = (raw[-1] if raw else "").split("|")
        out["blocked_rules"] = int(blocked)
        if int(blocked) > 0:
            out["state"] = "blocked"
            out["detail"] = ("이 python 에 인바운드 차단 규칙이 %s개 있습니다 — "
                             "방화벽 팝업에서 '차단'을 누르면 생깁니다. "
                             "Block 은 Allow 보다 우선해서, 이게 있으면 폰은 못 닿습니다."
                             % blocked)
        elif int(allowed) > 0:
            out["state"] = "allowed"
            out["detail"] = "인바운드 허용 규칙 %s개" % allowed
        else:
            # 규칙이 아예 없으면 기본 동작(차단)이다. '모름'이 아니라 '막힘'에 가깝다.
            out["state"] = "blocked"
            out["detail"] = ("이 python 에 인바운드 허용 규칙이 없습니다 — "
                             "Windows 기본값은 차단이라 폰이 못 닿습니다.")
    except Exception as e:
        out["detail"] = "확인 실패: %s" % e
    out["program"] = exe
    out["port"] = int(port)
    return out


def build_app(mivis_app, calls, token: str):
    """FastAPI 인스턴스를 만든다. 테스트가 서버 없이 이걸 직접 쓸 수 있게 분리했다."""
    # ⚠ openapi_url 도 끈다. docs 만 끄면 `/openapi.json` 이 **인증 없이** 남아
    #   경로·스키마 전체를 광고한다. 토큰 뒤에 있어야 할 입구에서 지도를 나눠 주는 셈이다.
    api = FastAPI(title="MIVIS mobile gateway",
                  docs_url=None, redoc_url=None, openapi_url=None)

    def _auth(request: Request):
        """Bearer 토큰 검사. 실패는 전부 401 로 같게 답한다(어디서 틀렸는지 안 알려준다)."""
        got = (request.headers.get("authorization") or "")
        if not got.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="unauthorized")
        # bytes 로 비교한다 — str 끼리면 비ASCII 가 섞인 헤더에 compare_digest 가 TypeError 를 내
        # 401 대신 500 이 났다.
        if not hmac.compare_digest(got[7:].strip().encode("utf-8", "surrogateescape"),
                                   token.encode("utf-8")):
            raise HTTPException(status_code=401, detail="unauthorized")

    def _character_name() -> str:
        """지금 말하는 캐릭터 이름. 폰이 말풍선에 화자를 적는 데 쓴다.

        PC 화면은 말풍선 머리에 캐릭터 이름을 적는다(ELAINA · OPERATOR). 폰이 그걸 못
        하면 답변이 '누가 한 말'이 아니라 그냥 회색 덩어리로 보인다 — 같은 제품으로
        보이려면 이 한 줄이 필요하다.
        """
        try:
            return str((mivis_app.config.get("ui") or {}).get("character") or "").strip()
        except Exception:
            return ""

    def _call_or_404(call_id: str):
        session = calls.get(call_id)
        if session is None:
            raise HTTPException(status_code=404, detail="no such call")
        return session

    # ─── 살아 있는가 ─────────────────────────────────────────────────────────
    @api.get("/v1/health")
    async def health(request: Request):
        _auth(request)
        # 앱이 켜져 있어도 LLM 이 아직 안 붙었으면 통화를 걸어봐야 답이 없다.
        # 폰이 "MIVIS 준비 중"과 "MIVIS 꺼짐"을 구분할 수 있어야 한다.
        return {
            "ok": True,
            "character": _character_name(),
            "llm": mivis_app.llm_client is not None,
            "tts": mivis_app.voice_synthesis is not None and bool(mivis_app.tts_enabled),
            "active_calls": calls.active(),
        }

    # ─── 통화 ────────────────────────────────────────────────────────────────
    @api.post("/v1/call/start")
    async def call_start(request: Request):
        _auth(request)
        # 폰이 재생할 수 있는 음성 형식을 말할 수 있다(선택). 안 말하면 WAV 다 —
        # Ogg/Opus 추출은 안드로이드 10 부터라, 모르는 상대에게 밀어 넣으면
        # 그 기기에서 **소리가 조용히 안 난다**.
        accept = None
        try:
            body = await request.json()
            if isinstance(body, dict):
                a = body.get("accept")
                if isinstance(a, (list, tuple)):
                    accept = list(a)
        except Exception:
            pass          # 몸통이 없는 것은 정상이다(예전 앱은 안 보낸다)
        # 막는 일(SQLite·화면 푸시)은 스레드로 — 이벤트 루프에서 하면 그동안 SSE·음성 조각이 멈춘다.
        res = await run_in_threadpool(calls.start, accept=accept)
        if not res.get("ok"):
            raise HTTPException(status_code=503, detail=res.get("error") or "cannot start")
        return {**res, "character": _character_name()}

    @api.post("/v1/call/{call_id}/say")
    async def call_say(call_id: str, request: Request):
        _auth(request)
        session = _call_or_404(call_id)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="bad json")
        body = body or {}
        res = await run_in_threadpool(calls.say, call_id, body.get("text") or "", body.get("turn_id"))
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "cannot say")
        _begin_budget(session.cid, res.get("turn_id"), body.get("sent_at_ms"))
        return res

    def _begin_budget(cid: str, turn_id, sent_at_ms):
        """턴 예산(설계서 §8.1)의 tx 구간을 연다 — 폰이 발신 시각을 보냈을 때만.

        tx(폰→PC 전송)는 서버 혼자서는 잴 수 없다. `/say` 계약에 발신 시각이 없어서
        `mobile_metrics` 의 tx 는 지금까지 **항상 null** 이었다. 그래서 선택 필드
        `sent_at_ms`(폰의 epoch ms)를 받는다.

        ⚠ 기기 시계가 어긋나면 음수나 거대한 값이 나온다. 그 판정은 **여기서 하지
          않는다** — TurnBudget._set_tx 한 곳에서만 거른다(같은 규칙이 두 군데 있으면
          언젠가 갈라진다). 거기서 음수·10초 초과·숫자 아님을 전부 null 로 떨어뜨린다.
        ⚠ 안 보내면 아무 턴도 열지 않는다. 열어 두면 tx 만 null 인 빈 예산이 매 턴
          쌓이는데, 그건 계측이 아니라 잡음이다(§1.2 — 못 잰 것은 없다고 말한다).
        ⚠ say 는 202 성격이라 여기까지 밀리초 안에 온다(calls.say 는 LLM 스레드를
          띄우고 곧바로 반환한다). 그래서 이 시점을 '접수 시각'으로 써도 된다.
        registry 는 호출 시점에 꺼낸다 — 등록 순서에 기대지 않기 위해서다.
        """
        if sent_at_ms is None:
            return
        store = deps.registry.get("metrics")
        if store is None:
            return
        try:
            store.begin_turn(cid, turn_id or "", sent_at_ms=sent_at_ms)
        except Exception as e:
            # 계측이 통화를 막지 않는다 — 이 실패로 사용자의 말이 사라지면 본말전도다.
            logger.debug("턴 예산 시작 실패(무시, cid=%s): %s", cid, e)

    @api.post("/v1/call/{call_id}/listen")
    async def call_listen(call_id: str, request: Request,
                          turn_id: str = "", sr: int = 16000, duplex: int = 0):
        """PTT 를 누르고 있는 **동안** 올라오는 원본 음성 → PC 에서 받아적어 대화에 넣는다.

        왜 스트리밍인가 (설계서 §2.3 · §8.1)
        ------------------------------------
        말이 끝난 **뒤에** 통째로 올리면 그 업로드 시간이 고스란히 지연이 된다. 몸통을
        흘려 보내면 손가락을 떼는 순간 오디오는 이미 PC 에 있고, tx 구간이 사실상 0 이
        된다. 요청 하나로 끝나므로 조각 번호를 맞출 일도 없다 — 연결이 끊기면 그 턴만
        실패하고, 그건 정직한 결과다.

        왜 Opus 가 아니라 원본 PCM 인가
        -------------------------------
        설계서 §10 이 스스로 적어 뒀다 — 하드웨어 AEC/NS 를 주는 `VOICE_COMMUNICATION`
        소스는 **16kHz 모노 고정**이고, Whisper 도 16k 로 리샘플한다. 그 사이에 코덱을
        끼우면 얻는 것 없이 지연과 네이티브 의존성만 는다. 16k 모노는 32 kB/s 라
        WireGuard 위에서 무시할 양이다. (Opus 는 **내려보내는** TTS 에서 값을 한다.)

        ⚠ 받아적기가 **빈 문자열이면 대화에 넣지 않는다.** 사용자가 눌렀다 아무 말도
          안 한 것이고, 그때 LLM 을 깨우면 MIVIS 가 허공에 답한다.
        """
        _auth(request)
        session = _call_or_404(call_id)
        engine = getattr(mivis_app, "stt_engine", None)
        if engine is None or not engine.available:
            # 폰이 폴백할 수 있게 **왜** 안 되는지 알려 준다.
            raise HTTPException(status_code=503, detail="PC 에 로컬 음성 인식이 없습니다")

        # 몸통을 흘리며 받는다. 상한을 넘으면 그 자리에서 끊는다 — 다 받아 놓고
        # 버리면 그동안 메모리와 시간을 쓴 셈이다.
        # 전이중 바지인 — 말하는 도중에 끼어들면 **조각이 도착하는 그 순간** 알아챈다.
        # EOF 까지 기다렸다 판정하면 이미 MIVIS 가 할 말을 다 한 뒤다.
        gate = None
        if duplex:
            from .mobile_vad import SpeechGate
            b = ((_cfg(mivis_app).get("barge") or {}) if isinstance(_cfg(mivis_app), dict) else {})
            gate = SpeechGate(rms=float(b.get("rms") or 0.01),
                              frames=int(b.get("frames") or 2),
                              frame_bytes=int(sr * 2 * 0.1))      # 100ms 프레임으로 다시 묶어 잰다

        buf = bytearray()
        t_first = None
        async for chunk in request.stream():
            if not chunk:
                continue
            if t_first is None:
                t_first = time.time()
            buf.extend(chunk)
            if gate is not None and gate.feed(chunk):
                _barge_in(session)
            if len(buf) > MAX_AUDIO_BYTES:
                raise HTTPException(status_code=413, detail="audio too large")

        seconds = len(buf) / float(max(sr, 1) * 2)
        if len(buf) < MIN_LISTEN_BYTES:
            # 100ms 도 안 되는 건 발화가 아니다. 400 으로 답해 폰이 "다시 말해 주세요"
            # 를 띄우게 한다 — 조용히 성공으로 처리하면 버튼이 고장 난 것처럼 보인다.
            raise HTTPException(status_code=400, detail="너무 짧습니다")

        t0 = time.time()
        # 모델을 다시 올리면 몇 초 걸린다 — 이벤트 루프에서 돌리면 그동안 모든 요청이 멈췄다.
        res = await run_in_threadpool(engine.transcribe, bytes(buf), sample_rate=sr)
        stt_ms = int((time.time() - t0) * 1000)
        if not res.get("ok"):
            raise HTTPException(status_code=503, detail=res.get("error") or "인식 실패")

        text = (res.get("text") or "").strip()
        tid = turn_id or ("v%d" % int(time.time() * 1000))

        # 원본은 남긴다. 받아적은 글자가 틀렸을 때 귀로 확인할 방법이 있어야 한다 —
        # 폰 STT 시절 따로 올리던 '보험'이 여기서는 공짜다(이미 PC 에 있다).
        try:
            await run_in_threadpool(calls.save_audio, call_id, tid, _wav(bytes(buf), sr))
        except Exception as e:
            logger.debug("통화 원본 음성 저장 실패(무시): %s", e)

        if not text:
            return {"ok": True, "text": "", "turn_id": tid, "stt_ms": stt_ms,
                    "seconds": round(seconds, 2), "spoke": False}

        said = await run_in_threadpool(calls.say, call_id, text, tid)
        if not said.get("ok"):
            raise HTTPException(status_code=400, detail=said.get("error") or "cannot say")

        # 계측: tx 는 말하는 동안 이미 올라갔으므로 첫 바이트~끝을 tx 로 세지 않는다
        # (그건 발화 길이지 전송 시간이 아니다). stt 만 실측으로 남긴다.
        store = deps.registry.get("metrics")
        if store is not None:
            try:
                store.begin_turn(session.cid, said.get("turn_id") or tid)
                store.mark(session.cid, "stt", stt_ms)
            except Exception as e:
                logger.debug("턴 예산 기록 실패(무시): %s", e)

        return {"ok": True, "text": text, "turn_id": said.get("turn_id") or tid,
                "turn": said.get("turn"), "stt_ms": stt_ms,
                "seconds": round(seconds, 2), "spoke": True,
                "model": res.get("model")}

    def _barge_in(session):
        """사용자가 끼어들었다 — 지금 나가는 말을 **양쪽에서** 끊는다.

        한쪽만 끊으면 안 된다:
        · 서버만 끊으면 폰은 이미 받아 둔 조각을 계속 재생한다(몇 초 더 말한다).
        · 폰만 끊으면 서버가 남은 문장을 계속 합성해 다음 조각을 밀어 넣는다.
        그래서 출구(sink)를 끊고 `flush` 를 함께 보낸다.
        """
        try:
            sink = (getattr(mivis_app, "_call_sinks", None) or {}).get(session.cid)
            if sink is not None:
                sink.interrupt()
        except Exception as e:
            logger.debug("통화 출구 중단 실패(무시): %s", e)
        # 출구 중단은 지금 문장 하나만 끊는다(다음 문장의 begin() 이 표시를 지운다) —
        # 세대를 올려야 남은 문장이 다시 나오지 않는다.
        try:
            mivis_app._bump_tts_gen(session.cid)
        except Exception as e:
            logger.debug("끼어들기 세대 갱신 실패(무시): %s", e)
        try:
            session.emit("flush")
        except Exception:
            pass

    @api.post("/v1/call/{call_id}/audio")
    async def call_audio(call_id: str, request: Request):
        """STT 보험 — 폰이 받아적은 텍스트와 **함께** 올려 보내는 원본 음성.

        텍스트는 /say 로 먼저 가고 이건 뒤따라온다. 순서를 묶지 않는 게 핵심이다 —
        업로드를 기다렸다가 LLM 을 시작하면 폰 STT 가 빠른 이유가 사라진다.
        """
        # 인증이 먼저다 — Form/File 파라미터로 받으면 FastAPI 가 인증 전에 멀티파트를 끝까지
        # 받아 임시파일로 썼다(크기 상한 없이). 선언된 길이로 먼저 거르고, 인증 뒤에 연다.
        _auth(request)
        _call_or_404(call_id)
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_AUDIO_BYTES + 64 * 1024:
            raise HTTPException(status_code=413, detail="audio too large")
        form = await request.form()
        turn_id = str(form.get("turn_id") or "")
        file = form.get("file")
        if not turn_id or file is None or not hasattr(file, "read"):
            raise HTTPException(status_code=400, detail="turn_id 와 file 이 필요합니다")
        data = await file.read()
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="audio too large")
        res = await run_in_threadpool(calls.save_audio, call_id, turn_id, data)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "cannot save")
        # 경로는 내부 사정이다 — 폰에 알려줄 이유가 없다.
        return {"ok": True, "bytes": res.get("bytes", 0)}

    @api.get("/v1/call/{call_id}/audio/{seq}")
    async def call_audio_chunk(call_id: str, seq: int, request: Request):
        """MIVIS 가 내보낸 음성 조각 하나. 스트림이 알려준 url 로 받아 간다."""
        _auth(request)
        session = _call_or_404(call_id)
        path = calls.find_tts(session.cid, seq)
        if path is None:
            raise HTTPException(status_code=404, detail="no such chunk")
        mt = "audio/ogg" if path.suffix == ".opus" else "audio/wav"
        return FileResponse(str(path), media_type=mt)

    @api.get("/v1/call/{call_id}/stream")
    async def call_stream(call_id: str, request: Request):
        """SSE — 한국어 텍스트 델타와 일본어 음성 조각 알림이 순서대로 흐른다.

        음성은 바이트가 아니라 **가져갈 url** 로 온다(조각마다 따로 받고 실패한 것만
        다시 받게 — 폰은 지하철에서 끊긴다).
        """
        _auth(request)
        session = _call_or_404(call_id)
        # 연결마다 자기 커서로 읽는다(둘이 붙어도 나눠 갖지 않는다). 재접속이 Last-Event-ID 를
        # 보내면 거기서 잇고, 없으면 아직 아무 연결로도 안 나간 것부터.
        try:
            cursor = int(request.headers.get("last-event-id") or "")
        except ValueError:
            cursor = session.delivered

        def gen():
            pos = cursor
            yield "retry: 2000\n\n"
            while True:
                batch = session.wait_events(pos, SSE_KEEPALIVE_SEC)
                if batch is None:                    # 통화 종료(끝난 통화에 붙어도 바로 여기)
                    yield "event: end\ndata: {}\n\n"
                    return
                if not batch:
                    yield ": keepalive\n\n"          # 유휴 연결 유지
                    continue
                for seq, ev in batch:
                    pos = seq
                    session.mark_delivered(seq)
                    yield ("id: %d\nevent: %s\ndata: %s\n\n"
                           % (seq, ev.get("kind", "message"),
                              json.dumps(ev, ensure_ascii=False)))

        return StreamingResponse(gen(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",     # 중간 프록시가 모아 두지 않게
        })

    @api.post("/v1/call/{call_id}/end")
    async def call_end(call_id: str, request: Request):
        _auth(request)
        _call_or_404(call_id)
        return await run_in_threadpool(calls.end, call_id)

    # ─── 확장 모듈 ───────────────────────────────────────────────────────────
    #
    # 설계서(MIVIS_Mobile_설계서.md) §6·§7 의 계약은 통화보다 훨씬 넓다 — 활동 이벤트,
    # 작업 결과 뷰 모델, 링크 상태, 세션 복원, 계측, 푸시. 그걸 전부 이 파일에 넣으면
    # 한 파일이 3천 줄이 되고, 무엇보다 **한 기능이 죽으면 입구 전체가 안 뜬다.**
    #
    # 그래서 모듈마다 `register(api, deps)` 하나만 노출하게 하고, 여기서 하나씩 붙인다.
    # 붙이다 실패하면 **그 모듈만 빠지고 나머지는 산다** — 통화는 되는데 피드만 안 되는
    # 상태가, 폰이 아예 안 붙는 것보다 낫다.
    def _state_dir():
        from ..core import state_paths
        return state_paths.state_dir()

    deps = SimpleNamespace(
        auth=_auth,
        app=mivis_app,
        calls=calls,
        state_dir=_state_dir,
        character=_character_name,
        # 모듈끼리 서로를 찾는 자리. ⚠ 등록 순서에 기대지 말고 **호출 시점에** 꺼내라
        # (푸시가 이벤트 저장소를 찾는 것이 대표적이다).
        registry={},
    )

    # ⚠ 본체가 이미 연 이벤트 저장소가 있으면 **그걸 쓴다.** 같은 DB 파일을 두 인스턴스가
    #   열면 파일은 견디지만 subscribe 목록이 갈려 푸시가 절반만 나간다.
    existing = getattr(mivis_app, "mobile_events", None)
    if existing is not None:
        deps.registry["events"] = existing

    from . import mobile_events, mobile_jobs, mobile_link, mobile_metrics, mobile_push, mobile_session
    for name, mod in (
        ("events", mobile_events),
        ("jobs", mobile_jobs),
        ("link", mobile_link),
        ("metrics", mobile_metrics),
        ("session", mobile_session),
        ("push", mobile_push),          # 이벤트 저장소를 구독하므로 마지막에
    ):
        try:
            store = mod.register(api, deps)
            if store is not None:
                deps.registry[name] = store
        except Exception as e:
            logger.error("모바일 모듈 '%s' 등록 실패 — 그 기능만 빠진다: %s", name, e, exc_info=True)

    api.state.mobile = deps.registry

    # 통화 스트림 이벤트로 턴 예산을 채운다(설계서 §8.1 · MOBILE_CALL_SPEC 의 turn_budget/bdi_rail) — 통화마다
    # 관찰자를 꽂고, 관찰로 생긴 계측 이벤트는 같은 스트림으로 내보낸다. 저장소는 호출 시점에 꺼낸다.
    # 예산을 **여는** 것은 여기가 아니다 — 발신 시각을 실은 say(_begin_budget)와 PC 가 받아적은 listen 만 연다
    # (아무것도 못 잰 빈 예산은 잡음이다). 여기서는 열린 예산에 llm·tts 를 채우고 첫 오디오에서 닫는다.
    def _metrics_observer(session):
        def observe(kind, data):
            store = deps.registry.get("metrics")
            if store is None or kind in ("user_said", "turn_budget", "bdi_rail"):
                return []
            store.observe_event(session.cid, kind, data)
            return store.to_events(session.cid)
        return observe

    try:
        calls.observer_factory = _metrics_observer
    except Exception:
        pass

    @api.exception_handler(HTTPException)
    async def _err(request, exc):        # noqa: ANN001
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)

    return api


class MobileGateway:
    """게이트웨이 수명 관리 — 설정을 읽고, 판단하고, 스레드에서 uvicorn 을 돌린다."""

    def __init__(self, mivis_app, calls):
        self.app = mivis_app
        self.calls = calls
        self.thread: Optional[threading.Thread] = None
        self.bind = "127.0.0.1"
        self.port = DEFAULT_PORT

    def diagnose(self) -> Dict[str, Any]:
        """**폰 없이** '지금 폰이 닿을 수 있는가'를 판정한다.

        게이트웨이의 `/v1/preflight` 는 훌륭하지만 게이트웨이가 서빙한다 — 즉 이미
        닿을 수 있을 때만 돈다. 정작 사람을 막는 것들(loopback 바인딩, 방화벽 차단,
        Tailscale 꺼짐)은 전부 거기 닿기 **전**에 일어나고, 그때 폰 화면에는
        "PC 에 닿지 않음" 한 줄만 뜬다. 원인 넷이 같은 문장으로 뭉개진다.

        그래서 판정을 PC 로 가져온다. 여기서는 실제로 무엇이 열려 있는지 볼 수 있다.
        """
        cfg = _cfg(self.app)
        out: Dict[str, Any] = {
            "ok": True,
            "enabled": bool(cfg.get("enabled")),
            "running": bool(self.thread and self.thread.is_alive()),
            "bind": self.bind,
            "port": self.port,
            "bind_setting": str(cfg.get("bind") or ""),
            "reason": self._reject_reason(cfg),
        }
        # 이 PC 의 tailnet 주소 — 폰에 넣어야 할 바로 그 값이다.
        try:
            from .mobile_link import self_ipv4
            ip, why = self_ipv4(str(cfg.get("tailscale_exe") or ""))
        except Exception as e:
            logger.debug("tailnet 주소 조회 실패: %s", e)
            ip, why = "", "failed"
        out["tailnet_ip"] = ip
        out["tailnet_reason"] = why
        out["phone_url"] = ("http://%s:%d" % (ip, self.port)) if ip else ""

        # 실제로 귀를 연 주소가 loopback 이면 폰에서는 무슨 짓을 해도 안 닿는다.
        out["loopback_only"] = self.bind in ("127.0.0.1", "localhost", "::1")
        out["firewall"] = _firewall_state(self.port)
        return out

    def _reject_reason(self, cfg: Dict[str, Any]) -> Optional[str]:
        """띄우면 안 되는 이유. None 이면 띄워도 된다.

        **설정이 애매하면 띄우지 않는다.** 안 뜨면 폰이 안 될 뿐이지만, 잘못 뜨면
        집 밖에 문이 열린다.
        """
        if not cfg.get("enabled"):
            return "설정에서 꺼져 있음 (mobile.enabled)"
        token = str(cfg.get("token") or "")
        if not token:
            return "토큰이 없음 (mobile.token) — 인증 없는 입구는 열지 않는다"
        if len(token) < MIN_TOKEN_LEN:
            return ("토큰이 너무 짧음 (%d자 < %d자) — 짧은 토큰은 없느니만 못한 안심을 준다"
                    % (len(token), MIN_TOKEN_LEN))
        if not token.isascii():
            return "토큰에 영문·숫자 아닌 글자가 있음 — HTTP 헤더로 보낼 수 없어 폰이 붙지 못한다"
        return None

    def _resolve_bind(self, cfg: Dict[str, Any]) -> str:
        """`mobile.bind` 를 실제로 귀를 열 주소로 옮긴다.

        `"tailscale"`(또는 `"auto"`) 이면 이 PC 의 tailnet IPv4 를 찾아 쓴다. 손으로
        `100.x.y.z` 를 적어 넣는 것과 결과는 같지만, 그 주소를 **어디서 봐야 하는지
        모르는 것**이 이 기능이 안 되는 가장 흔한 이유였다. 재인증으로 노드 IP 가
        바뀌어도 따라간다.

        ⚠ 못 찾으면 loopback 으로 물러난다. **0.0.0.0 으로는 절대 안 간다** —
        폰이 안 되는 것은 불편이지만, 카페 와이파이에서 0.0.0.0 은 사고다.
        """
        raw = str(cfg.get("bind") or "127.0.0.1").strip() or "127.0.0.1"
        if raw.lower() not in ("tailscale", "auto", "ts"):
            return raw
        from .mobile_link import self_ipv4
        ip, reason = self_ipv4(str(cfg.get("tailscale_exe") or ""))
        if ip:
            logger.info("모바일 bind=%s → tailnet 주소 %s 로 해석", raw, ip)
            return ip
        logger.warning(
            "모바일 bind=%s 인데 tailnet 주소를 못 구했다(%s) — loopback 으로 물러난다. "
            "폰에서 닿지 않는다. %s", raw, reason,
            {"missing": "Tailscale 이 설치돼 있지 않거나 경로를 못 찾음 "
                        "(mobile.tailscale_exe 로 지정 가능)",
             "stopped": "Tailscale 이 꺼져 있거나 로그인 전이다",
             "timeout": "tailscale status 가 응답하지 않는다",
             "no-ip": "이 노드에 tailnet IPv4 가 없다",
             }.get(reason, "원인 불명"))
        return "127.0.0.1"

    def start(self) -> bool:
        cfg = _cfg(self.app)
        reason = self._reject_reason(cfg)
        if reason:
            logger.info("모바일 게이트웨이 미기동 — %s", reason)
            return False

        self.bind = self._resolve_bind(cfg)
        try:
            self.port = int(cfg.get("port") or DEFAULT_PORT)
        except Exception:
            self.port = DEFAULT_PORT
        token = str(cfg["token"])

        try:
            import uvicorn
            api = build_app(self.app, self.calls, token)
        except Exception as e:
            logger.error("모바일 게이트웨이 준비 실패: %s", e, exc_info=True)
            return False

        def _serve():
            try:
                uvicorn.run(api, host=self.bind, port=self.port, log_level="warning")
            except Exception as e:
                logger.error("모바일 게이트웨이 종료(오류): %s", e)

        self.thread = threading.Thread(target=_serve, name="mobile-gateway", daemon=True)
        self.thread.start()
        if self.bind not in ("127.0.0.1", "localhost", "::1"):
            logger.info("모바일 게이트웨이 기동: http://%s:%d "
                        "(이 주소는 이 기계 밖에서 닿는다 — Tailscale 주소인지 확인할 것)",
                        self.bind, self.port)
        else:
            logger.info("모바일 게이트웨이 기동: http://%s:%d (loopback 전용 — "
                        "폰에서 쓰려면 mobile.bind 를 Tailscale 주소로)", self.bind, self.port)
        return True
