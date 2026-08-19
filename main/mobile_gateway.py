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
import queue
import threading
from typing import Any, Dict, Optional

# ⚠ 모듈 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 해석한다.
# 함수 안에서 import 하면 `Request` 를 못 찾아 경로 인자를 쿼리 파라미터로 오인하고,
# 모든 엔드포인트가 422 로 죽는다(실측).
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8138
# 토큰 최소 길이. 짧은 토큰은 없느니만 못한 안심을 준다.
MIN_TOKEN_LEN = 24
# 업로드 상한 — 통화 한 turn 의 음성. 이보다 크면 PTT 가 아니라 뭔가 잘못된 것이다.
MAX_AUDIO_BYTES = 8 * 1024 * 1024
# SSE 가 조용할 때 주석 한 줄을 보내는 간격(초). 중간 프록시·모바일 NAT 가 유휴 연결을
# 끊는 걸 막는다.
SSE_KEEPALIVE_SEC = 15.0


def _cfg(app) -> Dict[str, Any]:
    try:
        return dict((app.config or {}).get("mobile") or {})
    except Exception:
        return {}


def build_app(mivis_app, calls, token: str):
    """FastAPI 인스턴스를 만든다. 테스트가 서버 없이 이걸 직접 쓸 수 있게 분리했다."""
    api = FastAPI(title="MIVIS mobile gateway", docs_url=None, redoc_url=None)

    def _auth(request: Request):
        """Bearer 토큰 검사. 실패는 전부 401 로 같게 답한다(어디서 틀렸는지 안 알려준다)."""
        got = (request.headers.get("authorization") or "")
        if not got.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="unauthorized")
        if not hmac.compare_digest(got[7:].strip(), token):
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
        res = calls.start()
        if not res.get("ok"):
            raise HTTPException(status_code=503, detail=res.get("error") or "cannot start")
        return {**res, "character": _character_name()}

    @api.post("/v1/call/{call_id}/say")
    async def call_say(call_id: str, request: Request):
        _auth(request)
        _call_or_404(call_id)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="bad json")
        res = calls.say(call_id, (body or {}).get("text") or "",
                        (body or {}).get("turn_id"))
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "cannot say")
        return res

    @api.post("/v1/call/{call_id}/audio")
    async def call_audio(call_id: str, request: Request,
                         turn_id: str = Form(...), file: UploadFile = File(...)):
        """STT 보험 — 폰이 받아적은 텍스트와 **함께** 올려 보내는 원본 음성.

        텍스트는 /say 로 먼저 가고 이건 뒤따라온다. 순서를 묶지 않는 게 핵심이다 —
        업로드를 기다렸다가 LLM 을 시작하면 폰 STT 가 빠른 이유가 사라진다.
        """
        _auth(request)
        _call_or_404(call_id)
        data = await file.read()
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="audio too large")
        res = calls.save_audio(call_id, turn_id, data)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "cannot save")
        # 경로는 내부 사정이다 — 폰에 알려줄 이유가 없다.
        return {"ok": True, "bytes": res.get("bytes", 0)}

    @api.get("/v1/call/{call_id}/audio/{seq}")
    async def call_audio_chunk(call_id: str, seq: int, request: Request):
        """MIVIS 가 내보낸 음성 조각 하나. 스트림이 알려준 url 로 받아 간다."""
        _auth(request)
        session = _call_or_404(call_id)
        path = calls.tts_path(session.cid, seq)
        if not path.exists():
            raise HTTPException(status_code=404, detail="no such chunk")
        return FileResponse(str(path), media_type="audio/wav")

    @api.get("/v1/call/{call_id}/stream")
    async def call_stream(call_id: str, request: Request):
        """SSE — 한국어 텍스트 델타와 일본어 음성 조각 알림이 순서대로 흐른다.

        음성은 바이트가 아니라 **가져갈 url** 로 온다(조각마다 따로 받고 실패한 것만
        다시 받게 — 폰은 지하철에서 끊긴다).
        """
        _auth(request)
        session = _call_or_404(call_id)

        def gen():
            yield "retry: 2000\n\n"
            while True:
                try:
                    ev = session.events.get(timeout=SSE_KEEPALIVE_SEC)
                except queue.Empty:
                    yield ": keepalive\n\n"          # 유휴 연결 유지
                    continue
                if ev is None:                       # 통화 종료
                    yield "event: end\ndata: {}\n\n"
                    return
                yield ("event: %s\ndata: %s\n\n"
                       % (ev.get("kind", "message"),
                          json.dumps(ev, ensure_ascii=False)))

        return StreamingResponse(gen(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",     # 중간 프록시가 모아 두지 않게
        })

    @api.post("/v1/call/{call_id}/end")
    async def call_end(call_id: str, request: Request):
        _auth(request)
        _call_or_404(call_id)
        return calls.end(call_id)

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
        return None

    def start(self) -> bool:
        cfg = _cfg(self.app)
        reason = self._reject_reason(cfg)
        if reason:
            logger.info("모바일 게이트웨이 미기동 — %s", reason)
            return False

        self.bind = str(cfg.get("bind") or "127.0.0.1").strip() or "127.0.0.1"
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
