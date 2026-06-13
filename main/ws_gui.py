"""
JarvisWsGUI — Electron(WebSocket) 백엔드용 GUI drop-in.

JarvisWebGUI 와 동일한 public 인터페이스를 제공하되, JS 호출 대신 로컬
WebSocket 으로 {fn, args} 를 Electron 렌더러에 보낸다. 렌더러는 window[fn](...args) 를
호출(chat.js 의 addJarvisMessage/startJarvisStreaming/appendToStreaming/finishStreaming 등).

JS→Py(on_send_message 등)는 WS 로 받아 기존 JsApi 로 디스패치(콜백/스레드 재사용).
파일/콘솔/지도 client_id 등 "반환값" API 는 Electron 메인(Node)이 직접 처리하므로 여기서
다루지 않는다.

스레드 모델: JarvisApp 콜백은 별도 스레드에서 gui.add_jarvis_message 등을 호출한다.
WS 전송은 uvicorn asyncio 루프에서 일어나야 하므로 run_coroutine_threadsafe 로 넘긴다.
설정/BDI 디버그 다이얼로그는 기존 Tkinter 를 데몬 스레드에서 유지(JarvisWebGUI 와 동일).
"""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import threading
import tkinter as tk
import uuid
from typing import Any, Callable, Dict, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn

from .settings_window import SettingsWindow
from .webview_gui import JsApi

logger = logging.getLogger(__name__)

WS_HOST = "127.0.0.1"
WS_PORT = 8137

# WS 로 받는(JS→Py) 메서드 — 나머지(fs/term/open_app/get_map_client_id)는 Node 가 처리.
_WS_INBOUND = {
    "on_ready", "on_send_message", "on_voice_toggle", "on_reset",
    "on_open_bdi_debug", "on_open_settings", "on_exit", "on_toggle_view",
}


class JarvisWsGUI:
    """JarvisWebGUI 와 동일 인터페이스의 WebSocket(Electron) 구현."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 on_started: Optional[Callable] = None,
                 single_mode: bool = False):
        self.config = config or {}
        self._on_started = on_started
        self._single_mode = single_mode

        self.callbacks: Dict[str, Callable] = {}
        self.is_listening = False
        self.is_thinking = False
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
        self._out_lock = threading.Lock()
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

            @self._app.websocket("/ws")
            async def _ws(websocket: WebSocket):   # noqa: ANN001
                await websocket.accept()
                gui._loop = asyncio.get_running_loop()
                gui._conn = websocket
                gui._flush_out()
                logger.info("Electron 렌더러 WS 연결됨")
                try:
                    while True:
                        msg = await websocket.receive_json()
                        if msg.get("method") == "__resp":      # JS→Py 요청 응답
                            gui._resolve_response(msg.get("reqId"), msg.get("result"))
                        else:
                            gui._dispatch(msg.get("method"), msg.get("args", []) or [])
                except WebSocketDisconnect:
                    pass
                except Exception as e:
                    logger.debug("ws 수신 오류: %s", e)
                finally:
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
        try:
            fn(*args)
        except Exception as e:
            logger.debug("dispatch %s 오류: %s", method, e)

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

    def _send_payload(self, payload: Dict[str, Any]):
        text = json.dumps(payload, ensure_ascii=False)
        loop, conn = self._loop, self._conn
        if loop is not None and conn is not None:
            try:
                asyncio.run_coroutine_threadsafe(conn.send_text(text), loop)
                return
            except Exception as e:
                logger.debug("ws 전송 오류: %s", e)
        with self._out_lock:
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

    def _flush_out(self):
        with self._out_lock:
            pending = self._out_queue[:]
            self._out_queue.clear()
        for p in pending:
            try:
                asyncio.run_coroutine_threadsafe(self._conn.send_text(p), self._loop)
            except Exception:
                pass

    # ─── 준비 / 로딩 ──────────────────────────────────────────────────────────
    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        return self._webview_ready.wait(timeout)

    def hide_loading(self):
        self._send("hideLoadingScreen")

    # ─── 메시지 / 상태 API (Py → JS) ──────────────────────────────────────────
    def add_user_message(self, message: str):
        self._send("addUserMessage", message)

    def add_jarvis_message(self, message: str):
        self._send("addJarvisMessage", message)

    def set_character(self, preset: dict):
        """화면 캐릭터 프리셋 전환(이미지 베이스/이름/표정). preset 은 JSON 직렬화 가능 dict."""
        try:
            json.dumps(preset, ensure_ascii=False)   # 직렬화 가능성 사전 검증
        except Exception as e:
            logger.warning("set_character: preset 직렬화 불가 — 무시: %s", e)
            return
        self._send("setCharacter", preset)

    def start_jarvis_message_streaming(self):
        self._streaming_id = str(uuid.uuid4())[:8]
        self._send("startJarvisStreaming", self._streaming_id)

    def append_to_last_message(self, text: str):
        if self._streaming_id is None:
            return
        self._send("appendToStreaming", self._streaming_id, text)

    def finish_last_message(self):
        if self._streaming_id is None:
            return
        self._send("finishStreaming", self._streaming_id)
        self._streaming_id = None

    def set_thinking(self, is_thinking: bool):
        self.is_thinking = is_thinking
        self._send("setThinking", bool(is_thinking))

    def set_listening(self, is_listening: bool):
        self.is_listening = is_listening
        self._send("setListening", bool(is_listening))

    def clear_conversation(self):
        self._send("clearConversation")
        self.add_jarvis_message("대화가 초기화되었습니다. 무엇을 도와드릴까요?")

    # ─── 창 제어 (Electron 이 창을 소유 — 통합은 phase 6) ──────────────────────
    def close(self):
        self._exit_requested = True
        self._send("jarvisExit")     # 렌더러/메인이 Electron 종료 처리(phase 6)

    def hide_main(self):
        self._send("jarvisHide")

    def show_main(self):
        self._send("jarvisShow")

    # ─── 설정 창 / 콜백 ────────────────────────────────────────────────────────
    def open_settings_window(self, current_config: Dict[str, Any],
                             on_save: Callable[[Dict[str, Any]], None]):
        def _open():
            try:
                SettingsWindow(self.root, current_config, on_save)
            except Exception as e:
                logger.error("설정 창 오류: %s", e)
        self.run_on_tk_thread(_open)

    def register_callback(self, event: str, callback: Callable):
        self.callbacks[event] = callback

    # ─── Tk 다이얼로그 스레드 ──────────────────────────────────────────────────
    def _tk_mainloop(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("JARVIS Dialogs")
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
