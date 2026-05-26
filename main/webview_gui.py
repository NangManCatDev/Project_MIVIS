"""
JARVIS WebView GUI - 카카오톡 스타일 대화형 인터페이스
pywebview 기반 HTML/CSS/JS 채팅 UI
"""
import json
import queue
import threading
import uuid
import logging
import tkinter as tk
from pathlib import Path
from typing import Optional, Callable, Dict, Any

import webview

from .gui import SettingsWindow

logger = logging.getLogger(__name__)

# 정적 파일 경로
STATIC_DIR = Path(__file__).parent / "static"


def _resolve_target_screen(idx):
    """주어진 인덱스 idx 에 해당하는 webview.Screen 을 반환.

    인덱스 범위 초과 / API 미지원 시 None 반환 (pywebview 가 primary 사용).
    """
    if idx is None:
        return None
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return None
    try:
        screens = list(webview.screens)
    except Exception as e:
        logger.debug(f"webview.screens 조회 실패: {e}")
        return None
    if not screens:
        return None
    if idx < 0 or idx >= len(screens):
        logger.warning(
            f"main_display={idx} 가 범위(0~{len(screens)-1})를 벗어남 — primary 폴백"
        )
        return screens[0]
    return screens[idx]


class JsApi:
    """JavaScript → Python 브리지 클래스"""

    def __init__(self, gui: 'JarvisWebGUI'):
        self._gui = gui

    def on_ready(self):
        """JS 로드 완료 → 큐에 쌓인 JS 호출 플러시"""
        self._gui._on_webview_ready()

    def on_send_message(self, text: str):
        cb = self._gui.callbacks.get("send_chat_message")
        if cb:
            threading.Thread(target=cb, args=(text,), daemon=True).start()

    def on_voice_toggle(self):
        cb = self._gui.callbacks.get("toggle_listening")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def on_reset(self):
        cb = self._gui.callbacks.get("reset_conversation")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def on_open_settings(self):
        cb = self._gui.callbacks.get("open_settings")
        if cb:
            self._gui.run_on_tk_thread(cb)

    def on_open_bdi_debug(self):
        cb = self._gui.callbacks.get("open_bdi_debug")
        if cb:
            self._gui.run_on_tk_thread(cb)

    def on_exit(self):
        """EXIT 버튼 — JARVIS 전체 종료 요청"""
        cb = self._gui.callbacks.get("request_exit")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def get_map_client_id(self) -> str:
        naver_cfg = self._gui.config.get("naver", {})
        return naver_cfg.get("client_id", "")


class JarvisWebGUI:
    """
    JARVIS 메인 GUI - pywebview 기반 카카오톡 스타일 채팅 UI.
    JarvisMainGUI와 동일한 public interface를 제공합니다.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}

        # 콜백 함수들 (app.py가 register_callback으로 등록)
        self.callbacks: Dict[str, Callable] = {}

        # 상태
        self.is_listening = False
        self.is_thinking = False

        # 내부 상태
        self._webview_window: Optional[webview.Window] = None
        self._js_queue: list = []          # webview 준비 전 쌓이는 JS 호출
        self._js_queue_lock = threading.Lock()
        self._webview_ready = threading.Event()

        # 숨겨진 Tk root - 설정/디버그 다이얼로그용 (데몬 스레드에서 생성됨)
        self.root: Optional[tk.Tk] = None

        # Tk 스레드에서 실행할 콜백 큐 (스레드 안전)
        self._tk_queue: queue.Queue = queue.Queue()

        # Tk root 준비 완료 신호
        self._tk_root_ready = threading.Event()

        # 스트리밍 상태
        self._streaming_id: Optional[str] = None

        # 키오스크 모드(라즈베리파이) — EXIT 버튼 정상 흐름 이외의 창 닫기 차단용 플래그.
        # close() 가 호출될 때만 True 로 바뀌어 closing 이벤트가 실제 종료를 허용.
        self._exit_requested = False

    # ─── 생명주기 ─────────────────────────────────────────────────────────────

    def initialize(self) -> bool:
        """GUI 초기화"""
        try:
            # pywebview 창 생성 (아직 시작하지 않음)
            # tk.Tk()는 run()에서 시작하는 데몬 스레드 내부에서 생성됨
            width = self.config.get("ui", {}).get("window_width", 1000)
            height = self.config.get("ui", {}).get("window_height", 700)

            js_api = JsApi(self)
            html_path = (STATIC_DIR / "index.html").as_uri()

            # 디스플레이 지정 — run.py 의 MAIN_UI_DISPLAY 가 환경변수로 전달됨
            # 키오스크 모드 — 시작 즉시 풀스크린 (Second UI 와 동일). 라즈베리파이 배포용.
            # width/height/min_size 는 풀스크린에서는 무시되나, 비-풀스크린 폴백을 위해 유지.
            create_kwargs: Dict[str, Any] = dict(
                title="JARVIS - Just A Rather Very Intelligent System",
                url=html_path,
                js_api=js_api,
                width=width,
                height=height,
                min_size=(600, 400),
                background_color='#0a0a0a',
                text_select=True,
                fullscreen=True,
            )
            # 디스플레이 지정은 config.json 의 ui.main_display 에서 읽음 (설정 다이얼로그로 변경)
            main_display_idx = self.config.get("ui", {}).get("main_display", 0)
            target_screen = _resolve_target_screen(main_display_idx)
            if target_screen is not None:
                create_kwargs["screen"] = target_screen

            self._webview_window = webview.create_window(**create_kwargs)
            self._webview_window.events.closing += self._on_window_closing

            return True
        except Exception as e:
            logger.error(f"WebViewGUI 초기화 실패: {e}")
            return False

    def run(self):
        """GUI 실행 (메인 스레드 blocking)"""
        # Tk mainloop는 daemon 스레드에서 실행 (다이얼로그용)
        # tk.Tk()도 이 스레드 내부에서 생성해야 TCL 스레드 제약을 만족함
        tk_thread = threading.Thread(target=self._tk_mainloop, daemon=True)
        tk_thread.start()

        # Tk root가 준비될 때까지 대기 (최대 5초)
        self._tk_root_ready.wait(timeout=5)

        # pywebview는 반드시 메인 스레드에서 실행
        webview.start(debug=False)

    def close(self):
        """GUI 종료 — EXIT 버튼 / visualize_screen EXIT 신호 정상 흐름.

        _exit_requested 를 True 로 설정해야 closing 이벤트 차단 로직이 통과한다.
        """
        self._exit_requested = True
        try:
            if self._webview_window:
                self._webview_window.destroy()
        except Exception:
            pass
        try:
            if self.root:
                self.root.quit()
        except Exception:
            pass

    def _tk_mainloop(self):
        """Tk mainloop (daemon 스레드) - 다이얼로그 전용.
        tk.Tk()를 이 스레드 내부에서 생성해야 TCL 스레드 제약을 만족함.
        (TCL은 자신을 초기화한 스레드에서만 조작 가능)
        """
        try:
            # Tk root를 이 스레드(데몬 스레드)에서 직접 생성
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("JARVIS Dialogs")
            self.root.protocol("WM_DELETE_WINDOW", self.close)

            # 큐 폴링 시작 후 준비 신호
            self._poll_tk_queue()
            self._tk_root_ready.set()

            self.root.mainloop()
        except Exception as e:
            logger.error(f"Tk mainloop 오류: {e}")
            self._tk_root_ready.set()  # 오류 시에도 블록 해제

    def _poll_tk_queue(self):
        """Tk 스레드에서 큐에 쌓인 콜백을 실행 (100ms 간격 폴링)"""
        try:
            while not self._tk_queue.empty():
                func = self._tk_queue.get_nowait()
                func()
        except queue.Empty:
            pass
        except Exception as e:
            logger.error(f"Tk 큐 콜백 실행 오류: {e}")
        finally:
            if self.root:
                try:
                    self.root.after(100, self._poll_tk_queue)
                except Exception:
                    pass

    def run_on_tk_thread(self, func: Callable):
        """임의 스레드에서 호출 가능 - Tk mainloop 스레드에서 func를 실행"""
        self._tk_queue.put(func)

    def _on_window_closing(self):
        """pywebview 창 닫기 이벤트.

        키오스크 모드: EXIT 버튼이 close() 를 호출하지 않았다면 (= _exit_requested 가 False)
        Alt+F4 / OS 종료 / 우발적 닫기 시도이므로 False 를 반환해 차단한다.
        """
        if not self._exit_requested:
            logger.info("창 닫기 시도 차단 — EXIT 버튼으로만 종료 가능")
            return False
        try:
            if self.root:
                self.root.quit()
        except Exception:
            pass
        return None

    # ─── pywebview 준비 완료 ──────────────────────────────────────────────────

    def _on_webview_ready(self):
        """JS의 on_ready() 호출 시 실행 - 큐에 쌓인 JS 플러시"""
        self._webview_ready.set()
        with self._js_queue_lock:
            queue = list(self._js_queue)
            self._js_queue.clear()
        for js in queue:
            self._eval_js(js)

    def _call_js(self, js: str):
        """스레드 안전한 JS 평가. 아직 준비 안 됐으면 큐에 저장."""
        if self._webview_ready.is_set():
            self._eval_js(js)
        else:
            with self._js_queue_lock:
                self._js_queue.append(js)

    def _eval_js(self, js: str):
        """실제 evaluate_js 호출"""
        try:
            if self._webview_window:
                self._webview_window.evaluate_js(js)
        except Exception as e:
            logger.debug(f"evaluate_js 오류: {e}")

    # ─── 메시지 API ───────────────────────────────────────────────────────────

    def add_user_message(self, message: str):
        """사용자 메시지 추가"""
        safe = _js_str(message)
        self._call_js(f"addUserMessage({safe})")

    def add_jarvis_message(self, message: str):
        """JARVIS 메시지 추가"""
        safe = _js_str(message)
        self._call_js(f"addJarvisMessage({safe})")

    def start_jarvis_message_streaming(self):
        """스트리밍 JARVIS 메시지 시작"""
        msg_id = str(uuid.uuid4())[:8]
        self._streaming_id = msg_id
        safe_id = _js_str(msg_id)
        self._call_js(f"startJarvisStreaming({safe_id})")

    def append_to_last_message(self, text: str):
        """스트리밍 청크 추가"""
        if self._streaming_id is None:
            return
        safe_id = _js_str(self._streaming_id)
        safe_chunk = _js_str(text)
        self._call_js(f"appendToStreaming({safe_id}, {safe_chunk})")

    def finish_last_message(self):
        """스트리밍 완료"""
        if self._streaming_id is None:
            return
        safe_id = _js_str(self._streaming_id)
        self._call_js(f"finishStreaming({safe_id})")
        self._streaming_id = None

    # ─── 상태 API ─────────────────────────────────────────────────────────────

    def set_thinking(self, is_thinking: bool):
        """생각 중 상태"""
        self.is_thinking = is_thinking
        val = "true" if is_thinking else "false"
        self._call_js(f"setThinking({val})")

    def set_listening(self, is_listening: bool):
        """음성 인식 상태"""
        self.is_listening = is_listening
        val = "true" if is_listening else "false"
        self._call_js(f"setListening({val})")

    def clear_conversation(self):
        """대화 초기화"""
        self._call_js("clearConversation()")
        # 초기화 안내 메시지
        self.add_jarvis_message("대화가 초기화되었습니다. 무엇을 도와드릴까요?")

    # ─── 설정 창 ──────────────────────────────────────────────────────────────

    def open_settings_window(self, current_config: Dict[str, Any],
                             on_save: Callable[[Dict[str, Any]], None]):
        """설정 창 열기 (기존 Tkinter SettingsWindow 재사용)"""
        def _open():
            try:
                SettingsWindow(self.root, current_config, on_save)
            except Exception as e:
                logger.error(f"설정 창 오류: {e}")
        self.run_on_tk_thread(_open)

    # ─── 콜백 등록 ────────────────────────────────────────────────────────────

    def register_callback(self, event: str, callback: Callable):
        """이벤트 콜백 등록"""
        self.callbacks[event] = callback


# ─── 유틸 ──────────────────────────────────────────────────────────────────────

def _js_str(value: str) -> str:
    """Python 문자열을 안전한 JS 문자열 리터럴로 변환 (json.dumps 활용)"""
    return json.dumps(str(value), ensure_ascii=False)
