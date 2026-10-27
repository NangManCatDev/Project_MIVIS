"""
MivisWsGUI — Electron(WebSocket) 백엔드용 GUI drop-in.

MivisWebGUI 와 동일한 public 인터페이스를 제공하되, JS 호출 대신 로컬
WebSocket 으로 {fn, args} 를 Electron 렌더러에 보낸다. 렌더러는 window[fn](...args) 를
호출(chat.js 의 addMivisMessage/startMivisStreaming/appendToStreaming/finishStreaming 등).

JS→Py(on_send_message 등)는 WS 로 받아 기존 JsApi 로 디스패치(콜백/스레드 재사용).
파일/콘솔/지도 client_id 등 "반환값" API 는 Electron 메인(Node)이 직접 처리하므로 여기서
다루지 않는다.

스레드 모델: MivisApp 콜백은 별도 스레드에서 gui.add_mivis_message 등을 호출한다.
WS 전송은 uvicorn asyncio 루프에서 일어나야 하므로 run_coroutine_threadsafe 로 넘긴다.
설정/BDI 디버그 다이얼로그는 기존 Tkinter 를 데몬 스레드에서 유지(MivisWebGUI 와 동일).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import queue
import threading
import tkinter as tk
import uuid
from typing import Any, Callable, Dict, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn

from .webview_gui import JsApi

logger = logging.getLogger(__name__)

WS_HOST = "127.0.0.1"
WS_PORT = 8137

# WS 로 받는(JS→Py) fire-and-forget 메서드 — 나머지(fs/term/open_app/get_map_client_id)는 Node 가 처리.
_WS_INBOUND = {
    "on_ready", "on_send_message", "on_voice_toggle", "on_reset",
    "on_open_settings", "on_exit", "on_toggle_view",
    # 멀티세션 fire-and-forget(반환 불필요)
    "set_active_conversation", "archive_conversation",
    # 세컨드 스크린 기기 이벤트 → 메인 대화 컨텍스트 (IPC-03)
    "on_second_event",
    # 사용 기록(최근 프로젝트/자주 연 항목) — 관측 즉시 던지고 잊는다
    "usage_note",
    # 로딩 화면 '다시 시도' — 해당 단계만 재실행
    "boot_retry",
}

# 반환값이 필요한 JS→Py 메서드(요청-응답). 설정 탭이 config/캐릭터/프롬프트를 Py 에서
# 읽어오고 저장한다. reqId 가 붙어 오며, 결과를 {method:'__resp',reqId,result} 로 돌려준다.
# (Node IPC 로는 처리 불가 — gui.config/CharacterManager/PromptManager/save 콜백이 Py 에 있음.)
_WS_RETURN = {
    "settings_get_config", "settings_save", "settings_save_character",
    "settings_list_characters", "settings_list_prompts", "settings_get_prompt",
    # 설정창 'AI 파일 접근' — OS 폴더 선택창(경로 문자열만 반환).
    "pick_folder",
    # 사용자 아바타 저장/삭제/조회. 파일 선택은 렌더러가 하고 여기는 바이트만 받는다.
    "user_avatar",
    # 엔진 서버(Style-Bert-VITS2)의 모델 목록/전환
    "tts_models", "tts_set_model",

    # 캐릭터 생성 탭(요청-응답). 활성화는 콜백, 진행 push 없음.
    "char_create_validate", "char_import_images", "char_import_ref_audio",
    "char_create_save", "char_activate",
    "char_load_examples", "char_save_examples",
    "bdi_get_state", "bdi_get_last_trace", "bdi_save_beliefs",
    # Health 앱 — app_parts/health.py 의 _health_* · webview_gui.JsApi · preload.js 와 같은 이름
    "health_day", "health_add", "health_update", "health_delete",
    "health_range", "health_estimate", "health_set_goals",
    "health_import_start", "health_import_status", "health_import_cancel",
    "health_watch",
    # 설정 탭 '폰 연결' 카드 — 폰 없이 '지금 폰이 닿을 수 있는가'를 판정한다.
    "mobile_status", "mobile_pair_qr",
    # 설정 탭 '상태 점검' — 바깥 서비스 점검(service_check.py). app._service_check.
    "service_check",
    # 설정 탭 '아침 브리핑 — 지금 들어 보기'. app._briefing_now.
    "briefing_now",
    # 빅픽처 홈 '예약된 일' 선반(읽기만). app._schedule_list.
    "schedule_list",
    # 설정 → LLM → Claude 계정(claude_auth.py). app._claude_auth(action, arg).
    "claude_auth",
    # PDF 학습 도구 — pdf_study.py · app_parts/pdf_study.py `_pdf_study_*` · webview_gui.JsApi ·
    # preload.js WS_RETURN_METHODS 와 같은 이름. ocr 은 즉시 반환하고 진행은 푸시로 온다.
    "pdf_study_open", "pdf_study_page", "pdf_study_ask",
    "pdf_study_quiz", "pdf_study_translate", "pdf_study_ocr",
    "bdi_cancel_run",        # 진행 중 백그라운드 작업 중단 (§13.2)
    "create_conversation", "list_conversations",
    "reopen_conversation", "delete_conversation", "rename_conversation",
    # 통화 탭 — 원본 음성 되짚기 / PC 에서 끊기
    "call_audio", "call_hangup",
    # 작업 모드 — 쓰기 도구 승인 카드의 승인/거부
    "approval_reply",
    # 기록 오버레이 전문 미리보기 — 읽기 전용(보관 해제 부작용 없음).
    "peek_conversation",
    # 세컨드 스크린 장치 어댑터 seam(§3.1~3.3). 어댑터 미등록이면 {ok:False} 를 돌려주고
    # 세컨드 렌더러가 데모 기기로 폴백한다.
    "second_device_list", "second_device_command",
    "second_device_pair_scan", "second_device_pair_add",   # FR-DEV-05 페어링
    # 사용 기록 조회/비우기 (FR-PNL-08/09)
    "usage_list", "usage_clear",
    "calendar_today", "memory_graph", "weather",
    # 대화 말풍선 안의 경로 지도 — [[ROUTE:id]] 마커가 좌표를 이걸로 받아 간다.
    "route_geometry",
    # 경로 카드 액션 — 출발지를 집으로 고정 / 경로를 기억에 저장
    "set_home_location", "remember_route",
    "google_status", "google_connect", "google_signout",
    "tasks_list", "tasks_set_done", "tasks_add",
}


class MivisWsGUI:
    """MivisWebGUI 와 동일 인터페이스의 WebSocket(Electron) 구현."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 on_started: Optional[Callable] = None,
                 single_mode: bool = False):
        self.config = config or {}
        self._on_started = on_started
        self._single_mode = single_mode

        self.callbacks: Dict[str, Callable] = {}
        self.is_listening = False
        self.is_thinking = False
        # '생각 중'은 대화별로 센다 — 여러 탭의 턴이 겹치면 먼저 끝난 턴이 다른 탭의 '생각 중'까지 풀었다(감사).
        self._thinking_cids: set = set()
        self._thinking_lock = threading.Lock()
        self._streaming_id: Optional[str] = None
        self._exit_requested = False
        self._webview_ready = threading.Event()

        # Tk 다이얼로그 (설정/BDI 디버그)
        self.root: Optional[tk.Tk] = None
        self._tk_queue: queue.Queue = queue.Queue()
        self._tk_root_ready = threading.Event()

        # WS
        self._jsapi = JsApi(self)              # JS→Py 디스패치 재사용
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._conn: Optional[WebSocket] = None
        self._out_queue: list = []             # 연결 전 Py→JS 버퍼
        self._out_lock = threading.Lock()      # 연결 확인·버퍼·연결 교체를 한 덩어리로
        # fire-and-forget JS→Py 는 한 줄로 세운 전용 스레드에서 — 이벤트 루프에서 돌리면 usage_note(SQLite
        # 최대 10초) 같은 것이 그동안 스트리밍 청크·모든 응답을 멈췄다(감사). 한 스레드라 순서는 지킨다.
        self._inbound_q: "queue.Queue" = queue.Queue()
        self._inbound_worker: Optional[threading.Thread] = None
        self._app: Optional[FastAPI] = None
        # Py→JS 요청-응답 (반환값이 필요한 호출용 — 예: read_web_page)
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._pending_lock = threading.Lock()
        self._req_seq = 0

    # ─── 생명주기 ───────────────────────────────────────────────────────────
    def initialize(self) -> bool:
        try:
            self._app = FastAPI()
            gui = self

            # ── 접속 허용 검사 ──────────────────────────────────────────────
            # 이 WS 는 settings_get_config 로 **config 전체(=평문 API 키)** 를 돌려준다.
            # WebSocket 은 CORS 적용을 안 받으므로, 인증이 없으면 같은 PC 에서 열린
            # 아무 웹페이지가 ws://127.0.0.1:8137/ws 에 붙어 키를 읽어갈 수 있다.
            #
            # 토큰은 Electron 이 기동할 때 만들어 자식 프로세스 env 로 넘긴다. 토큰이
            # 설정되지 않은 실행(개발자가 backend.py 를 직접 띄운 경우)은 예전처럼 통과시킨다
            # — 그 판단은 그 사람 몫이고, 여기서 막으면 개발 경로가 죽는다.
            expected = (os.environ.get("MIVIS_WS_TOKEN") or "").strip()

            @self._app.websocket("/ws")
            async def _ws(websocket: WebSocket):   # noqa: ANN001
                # ① Origin — 렌더러는 file:// 페이지라 Origin 이 없거나 'null' 이다.
                #    브라우저 탭에서 온 http(s) Origin 은 정상 경로가 아니다.
                origin = (websocket.headers.get("origin") or "").strip().lower()
                if origin and origin != "null" and not origin.startswith("file:"):
                    logger.warning("WS 접속 거부(Origin=%s)", origin[:60])
                    await websocket.close(code=1008)
                    return
                # ② 토큰
                if expected:
                    got = (websocket.query_params.get("token") or "").strip()
                    # compare_digest 는 str 에 비ASCII 가 섞이면 TypeError 를 던진다 —
                    # 거절해야 할 요청이 500 + 트레이스백이 되어 버린다. 바이트로 비교한다.
                    if not hmac.compare_digest(got.encode("utf-8", "ignore"),
                                               expected.encode("utf-8")):
                        logger.warning("WS 접속 거부(토큰 불일치)")
                        await websocket.close(code=1008)
                        return
                await websocket.accept()
                gui._loop = asyncio.get_running_loop()
                gui._attach(websocket)
                logger.info("Electron 렌더러 WS 연결됨")
                try:
                    while True:
                        msg = await websocket.receive_json()
                        if msg.get("method") == "__resp":      # Py→JS 요청에 대한 JS 응답
                            gui._resolve_response(msg.get("reqId"), msg.get("result"))
                        elif msg.get("reqId") is not None:     # JS→Py 요청(반환값 필요: settings_*)
                            gui._dispatch_return(
                                msg.get("method"), msg.get("args", []) or [], msg.get("reqId"))
                        else:
                            gui._dispatch(msg.get("method"), msg.get("args", []) or [])
                except WebSocketDisconnect:
                    pass
                except Exception as e:
                    logger.debug("ws 수신 오류: %s", e)
                finally:
                    with gui._out_lock:
                        if gui._conn is websocket:
                            gui._conn = None
            return True
        except Exception as e:
            logger.error("WsGUI 초기화 실패: %s", e)
            return False

    def run(self):
        """메인 스레드 blocking — Tk 다이얼로그 스레드 + 코디네이터 + uvicorn WS 서버."""
        threading.Thread(target=self._tk_mainloop, daemon=True).start()
        self._tk_root_ready.wait(timeout=5)
        if self._on_started is not None:
            threading.Thread(target=self._run_coordinator, daemon=True).start()
        uvicorn.run(self._app, host=WS_HOST, port=WS_PORT, log_level="warning")

    def _run_coordinator(self):
        try:
            self._on_started()
        except Exception as e:
            logger.error("로딩 코디네이터 오류: %s", e)

    # ─── JS→Py 디스패치 (JsApi 재사용) ────────────────────────────────────────
    def _dispatch(self, method: Optional[str], args: list):
        if method not in _WS_INBOUND:
            return
        fn = getattr(self._jsapi, method, None)
        if fn is None:
            return
        if self._inbound_worker is None or not self._inbound_worker.is_alive():
            self._inbound_worker = threading.Thread(target=self._inbound_loop, name="ws-inbound", daemon=True)
            self._inbound_worker.start()
        self._inbound_q.put((method, fn, args))

    def _inbound_loop(self):
        while True:
            method, fn, args = self._inbound_q.get()
            try:
                fn(*args)
            except Exception as e:
                logger.debug("dispatch %s 오류: %s", method, e)

    def _dispatch_return(self, method: Optional[str], args: list, req_id):
        """반환값이 필요한 JS→Py 요청(settings_*). JsApi 의 해당 메서드를 호출하고
        결과를 {method:'__resp', reqId, result} 로 렌더러에 돌려준다. JsApi 호출은
        파일 스캔/저장 콜백을 포함할 수 있어 asyncio 루프를 막지 않도록 스레드에서 실행한다."""
        def _run():
            if method not in _WS_RETURN:
                self._send_payload({"method": "__resp", "reqId": req_id,
                                    "result": None, "error": "허용되지 않은 메서드: %s" % method})
                return
            fn = getattr(self._jsapi, method, None)
            if fn is None:
                self._send_payload({"method": "__resp", "reqId": req_id,
                                    "result": None, "error": "없는 메서드: %s" % method})
                return
            try:
                result = fn(*args)
                self._send_payload({"method": "__resp", "reqId": req_id, "result": result})
            except Exception as e:
                logger.error("dispatch_return %s 오류: %s", method, e)
                self._send_payload({"method": "__resp", "reqId": req_id,
                                    "result": None, "error": str(e)})
        threading.Thread(target=_run, daemon=True).start()

    # JsApi 가 기대하는 hook 들
    def _on_webview_ready(self):
        already = self._webview_ready.is_set()
        self._webview_ready.set()
        if not already and self._single_mode:
            self._send("setSingleMonitorMode", True)

    def run_on_tk_thread(self, func: Callable):
        self._tk_queue.put(func)

    # ─── Py→JS 전송 (스레드 안전) ─────────────────────────────────────────────
    def _send(self, fn: str, *args):
        self._send_payload({"fn": fn, "args": list(args)})

    def push_js(self, fn: str, *args):
        """MivisWebGUI.push_js 와 동일 시그니처(Py→JS 단방향 푸시). Electron 은 _send 위임."""
        self._send(fn, *args)

    def _send_payload(self, payload: Dict[str, Any]):
        text = json.dumps(payload, ensure_ascii=False)
        # 연결 확인과 버퍼 넣기를 같은 락 안에서 — 예전엔 '연결 없음'을 본 직후 연결·비우기가 끝나면
        # 그 메시지가 다음 재접속까지 버퍼에 남았다(bootDone 이면 로딩 화면이 멈춘다).
        with self._out_lock:
            loop, conn = self._loop, self._conn
            if loop is None or conn is None:
                self._out_queue.append(text)
                return
            try:
                asyncio.run_coroutine_threadsafe(conn.send_text(text), loop)
            except Exception as e:
                logger.debug("ws 전송 오류: %s", e)
                self._out_queue.append(text)

    def request(self, fn: str, *args, timeout: float = 12.0):
        """Py→JS 호출 후 JS 의 반환값을 동기 대기(스레드에서 호출). 연결 없음/타임아웃 시 None.
        (예: read_web_page — 렌더러에서 페이지 텍스트를 받아온다.)"""
        if self._conn is None:
            return None
        with self._pending_lock:
            self._req_seq += 1
            req_id = self._req_seq
            ev = threading.Event()
            self._pending[req_id] = {"event": ev, "result": None}
        self._send_payload({"fn": fn, "args": list(args), "reqId": req_id})
        ok = ev.wait(timeout)
        with self._pending_lock:
            slot = self._pending.pop(req_id, None)
        return slot["result"] if (ok and slot) else None

    def _resolve_response(self, req_id, result):
        with self._pending_lock:
            slot = self._pending.get(req_id)
            if slot:
                slot["result"] = result
                slot["event"].set()

    def _attach(self, websocket):
        """새 연결을 끼우고 쌓인 것을 먼저 보낸다(이벤트 루프 안에서). 락 안에서 차례를 잡아 두므로
        그 뒤에 다른 스레드가 보내는 것은 버퍼 뒤에 선다."""
        with self._out_lock:
            self._conn = websocket
            pending = self._out_queue[:]
            self._out_queue.clear()
            for p in pending:
                try:
                    asyncio.ensure_future(websocket.send_text(p))
                except Exception:
                    pass

    # ─── 준비 / 로딩 ──────────────────────────────────────────────────────────
    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        return self._webview_ready.wait(timeout)

    def hide_loading(self):
        self._send("hideLoadingScreen")

    # ─── 부팅 로딩 화면 (MIVIS_로딩화면_요구사항설계서_v2.md §4) ────────────────
    # 렌더러의 boot_screen.js 가 window.bootStep / window.bootDone 으로 받는다.
    # 새 채널이 아니라 기존 _send 를 그대로 쓴다 — WS 연결 전 호출은 _out_queue 에
    # 쌓였다가 _attach() 로 전달되므로, 연결(실측 T+4.6s)보다 먼저 끝나는
    # cfg·db 단계가 유실되지 않는다.

    def boot_step(self, key: str, state: str, detail: str = "", ms: Optional[int] = None):
        payload: Dict[str, Any] = {"key": key, "state": state}
        if detail:
            payload["detail"] = detail
        if ms is not None:
            payload["ms"] = int(ms)
        self._send("bootStep", payload)

    def boot_log(self, level: str, tag: str, msg: str):
        """부팅 로그 한 줄 → 부팅 화면 우측 콘솔(FR-LOG). level: DEBUG/INFO/OK/WARN/ERROR."""
        self._send("bootLog", {"level": level, "tag": tag, "msg": msg})

    def bdi_act(self, name: str, state: str = "go", elapsed_ms: int = 0,
                run_id: Optional[str] = None):
        """도구 실행 1건 → 상태바 액션 큐(FR-BDI, 설계서 §13.3).

        run_id 는 Runner 가 생기는 Phase 6a 전까지 **None** 이다(턴 내 도구 호출).
        elapsed_ms 는 그 도구 한 번의 실행 시간 — 프런트의 누적 초(a.ms)와 다른 값이라
        어댑터가 durMs 로 따로 싣는다(ORC-513-c).
        """
        self._send("bdiAct", {"run_id": run_id, "name": name,
                              "state": state, "elapsed_ms": int(elapsed_ms or 0)})

    def bdi_run(self, phase: str, run_id: str, intention_id: str = "",
                goal: str = "", summary: str = "", elapsed_ms: int = 0):
        """백그라운드 run 수명주기 → 상태바 (설계서 §13.3).

        phase: start | end | cancelled | failed.
        ⚠ `start` 와 `end` 는 프런트에서 **다른 함수**다 — `runStart` 는 시작 전용이라
        큐를 비운다. end 를 runStart 로 보내면 실행이 리셋된다(ORC-513-a).
        """
        self._send("bdiRun", {"phase": phase, "run_id": run_id,
                              "intention_id": intention_id, "goal": goal,
                              "summary": summary, "elapsed_ms": int(elapsed_ms or 0)})

    def bdi_replan(self, reason: str, run_id: Optional[str] = None):
        """재계획은 1급 이벤트다(FR-BDI-04) — 큐에 사유와 함께 남는다."""
        self._send("bdiReplan", {"run_id": run_id, "reason": reason})

    def boot_done(self, elapsed_ms: Optional[int] = None):
        self._send("bootDone", {"elapsedMs": int(elapsed_ms) if elapsed_ms is not None else None})

    # ─── 메시지 / 상태 API (Py → JS) ──────────────────────────────────────────
    def add_user_message(self, message: str, conversation_id: str = None):
        self._send("addUserMessage", message, None, conversation_id)

    def add_mivis_message(self, message: str, conversation_id: str = None):
        self._send("addMivisMessage", message, None, conversation_id)

    # ─── 대화 복원(직전 세션) — 타이핑 없이 즉시 렌더 + 흐린 표시 ──────────────
    def add_user_message_instant(self, message: str, timestamp: str = "", conversation_id: str = None):
        self._send("addUserMessageInstant", message, timestamp, conversation_id)

    def add_mivis_message_instant(self, message: str, timestamp: str = "", conversation_id: str = None):
        self._send("addMivisMessageInstant", message, timestamp, conversation_id)

    def add_history_divider(self, label: str = "", conversation_id: str = None):
        self._send("addHistoryDivider", label, conversation_id)

    def set_character(self, preset: dict):
        """화면 캐릭터 프리셋 전환(이미지 베이스/이름/표정). preset 은 JSON 직렬화 가능 dict."""
        try:
            json.dumps(preset, ensure_ascii=False)   # 직렬화 가능성 사전 검증
        except Exception as e:
            logger.warning("set_character: preset 직렬화 불가 — 무시: %s", e)
            return
        self._send("setCharacter", preset)

    def settings_saved(self, result: dict):
        """설정 저장의 최종 결과를 설정 화면으로. settings_save 의 반환값은 '접수' 일 뿐이다."""
        try:
            json.dumps(result, ensure_ascii=False)
        except Exception as e:
            logger.warning("settings_saved: 직렬화 불가 — 무시: %s", e)
            return
        self._send("settingsSaved", result)

    def set_user_profile(self, profile: dict):
        """화면에 사용자 프로필 전달(이름·호칭·아바타 URL). set_character 와 같은 경로."""
        try:
            json.dumps(profile, ensure_ascii=False)
        except Exception as e:
            logger.warning("set_user_profile: 직렬화 불가 — 무시: %s", e)
            return
        self._send("setUserProfile", profile)

    def bdi_update(self, state: dict):
        """BDI 상태 변경을 렌더러로 푸시(BDI 탭 라이브 갱신)."""
        try:
            json.dumps(state, ensure_ascii=False)   # 직렬화 가능성 사전 검증
        except Exception as e:
            logger.warning("bdi_update: state 직렬화 불가 — 무시: %s", e)
            return
        self._send("bdiUpdate", state)

    def start_mivis_message_streaming(self, conversation_id: str = None):
        if not hasattr(self, "_streaming_ids"):
            self._streaming_ids = {}
        msg_id = str(uuid.uuid4())[:8]
        self._streaming_ids[conversation_id] = msg_id
        self._streaming_id = msg_id   # 하위호환
        self._send("startMivisStreaming", msg_id, conversation_id)

    def append_to_last_message(self, text: str, conversation_id: str = None):
        mid = getattr(self, "_streaming_ids", {}).get(conversation_id) or self._streaming_id
        if mid is None:
            return
        self._send("appendToStreaming", mid, text, conversation_id)

    def finish_last_message(self, conversation_id: str = None):
        mid = getattr(self, "_streaming_ids", {}).get(conversation_id) or self._streaming_id
        if mid is None:
            return
        self._send("finishStreaming", mid, conversation_id)
        if hasattr(self, "_streaming_ids"):
            self._streaming_ids.pop(conversation_id, None)
        self._streaming_id = None

    def set_thinking(self, is_thinking: bool, conversation_id: str = None):
        """화면의 '생각 중'은 도는 턴이 **하나라도** 있으면 켜 둔다. 렌더러·세컨드 중계·진행바가 모두
        첫 인자만 보므로, 대화별 집계는 여기서 끝내고 합친 값을 보낸다."""
        key = conversation_id or ""
        with self._thinking_lock:
            if is_thinking:
                self._thinking_cids.add(key)
            else:
                self._thinking_cids.discard(key)
            on = bool(self._thinking_cids)
        self.is_thinking = on
        # 한 턴이 끝났는데 다른 턴이 아직 돌면 보내지 않는다 — '켜짐'을 다시 보내면 진행바가 새 실행으로 다시 선다.
        if is_thinking or not on:
            self._send("setThinking", on, conversation_id)

    def set_listening(self, is_listening: bool):
        self.is_listening = is_listening
        self._send("setListening", bool(is_listening))

    def clear_conversation(self, conversation_id: str = None):
        self._send("clearConversation", conversation_id)
        self.add_mivis_message("대화가 초기화되었습니다. 무엇을 도와드릴까요?", conversation_id)

    # ─── 창 제어 (Electron 이 창을 소유 — 통합은 phase 6) ──────────────────────
    def close(self):
        self._exit_requested = True
        self._send("mivisExit")     # 렌더러/메인이 Electron 종료 처리(phase 6)

    def hide_main(self):
        self._send("mivisHide")

    def show_main(self):
        self._send("mivisShow")

    # ─── 콜백 ──────────────────────────────────────────────────────────────────
    def register_callback(self, event: str, callback: Callable):
        self.callbacks[event] = callback

    # ─── Tk 다이얼로그 스레드 ──────────────────────────────────────────────────
    def _tk_mainloop(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("MIVIS Dialogs")
            self._poll_tk_queue()
            self._tk_root_ready.set()
            self.root.mainloop()
        except Exception as e:
            logger.error("Tk mainloop 오류: %s", e)
            self._tk_root_ready.set()

    def _poll_tk_queue(self):
        try:
            while not self._tk_queue.empty():
                self._tk_queue.get_nowait()()
        except queue.Empty:
            pass
        except Exception as e:
            logger.error("Tk 큐 콜백 오류: %s", e)
        finally:
            if self.root:
                try:
                    self.root.after(100, self._poll_tk_queue)
                except Exception:
                    pass
