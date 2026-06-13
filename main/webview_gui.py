"""
JARVIS WebView GUI - 카카오톡 스타일 대화형 인터페이스
pywebview 기반 HTML/CSS/JS 채팅 UI
"""
import json
import queue
import subprocess
import threading
import uuid
import logging
import tkinter as tk
from pathlib import Path
from typing import Optional, Callable, Dict, Any

import webview

from .settings_window import SettingsWindow

logger = logging.getLogger(__name__)

# 정적 파일 경로
STATIC_DIR = Path(__file__).parent / "static"

# 하단 FILESYSTEM 패널(파일 탐색기 + 편집기) 제한값
_FS_MAX_EDIT_BYTES = 10 * 1024 * 1024  # 10MB 초과 파일은 편집기에서 열지 않음
_FS_MAX_ENTRIES    = 500               # 디렉터리당 표시 항목 상한

# 하단 CONSOLE(터미널) 설정
_TERM_TIMEOUT = 60                                  # 명령 1건 최대 실행 시간(초)
_TERM_SENTINEL = "<<<JVCWD>>>"                       # 실행 후 현재 디렉터리 회수용 마커
PROJECT_ROOT = Path(__file__).resolve().parent.parent   # 콘솔 시작 디렉터리(프로젝트 루트)

# SYSTEM 패널 하단 APPS 런처에서 띄울 외부 앱 — id → 후보 실행 경로(있는 첫 경로 실행).
# ▶ 앱 추가: 여기 한 줄 + static/apps.js 의 JARVIS_APPS 에 한 줄.
# (현재는 외부 앱 실행. Qt 이식 후엔 인앱 브라우저 탭 열기로 전환 예정)
_APPS = {
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    # 예) "code": [r"C:\Users\1\AppData\Local\Programs\Microsoft VS Code\Code.exe"],
}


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

    def on_toggle_view(self):
        """싱글모니터: '대시보드' 버튼 — 채팅을 숨기고 대시보드를 표시"""
        cb = self._gui.callbacks.get("toggle_view")
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def get_map_client_id(self) -> str:
        naver_cfg = self._gui.config.get("naver", {})
        return naver_cfg.get("client_id", "")

    # ─── 파일 탐색기 / 편집기 (하단 FILESYSTEM 패널) ──────────────────────────
    # 로컬 데스크톱 앱(사용자 본인 PC)에서 본인 파일을 보고 편집/저장하는 기능.
    # JS(fs_browser.js)가 호출하며 반환 dict 는 pywebview 가 Promise 로 전달한다.

    def fs_list(self, path: str = "") -> dict:
        """디렉터리 목록 조회. path 가 비면 홈 디렉터리부터."""
        try:
            base = (Path(path).expanduser() if path else Path.home()).resolve()
            if base.is_file():
                base = base.parent
            if not base.is_dir():
                return {"ok": False, "error": "디렉터리를 찾을 수 없습니다.", "path": str(base)}

            try:
                children = sorted(
                    base.iterdir(),
                    key=lambda c: (not _safe_is_dir(c), c.name.lower()),
                )
            except PermissionError:
                return {"ok": False, "error": "접근 권한이 없습니다.", "path": str(base)}

            entries = []
            for child in children:
                is_dir = _safe_is_dir(child)
                try:
                    size = 0 if is_dir else child.stat().st_size
                except OSError:
                    size = 0
                entries.append({
                    "name": child.name,
                    "path": str(child),
                    "is_dir": is_dir,
                    "size": size,
                })
                if len(entries) >= _FS_MAX_ENTRIES:
                    break

            parent = base.parent
            return {
                "ok": True,
                "path": str(base),
                "parent": str(parent) if parent != base else None,
                "home": str(Path.home()),
                "entries": entries,
                "truncated": len(children) > len(entries),
            }
        except Exception as e:
            logger.debug(f"fs_list 오류: {e}")
            return {"ok": False, "error": str(e), "path": path}

    def fs_read(self, path: str) -> dict:
        """텍스트(UTF-8) 파일 내용 읽기 — 편집기용."""
        try:
            p = Path(path).expanduser().resolve()
            if not p.is_file():
                return {"ok": False, "error": "파일이 아닙니다."}
            size = p.stat().st_size
            if size > _FS_MAX_EDIT_BYTES:
                mb = _FS_MAX_EDIT_BYTES // (1024 * 1024)
                return {"ok": False,
                        "error": f"편집기 한도 초과 ({size / 1048576:.1f}MB / 최대 {mb}MB)"}
            try:
                content = p.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                return {"ok": False, "error": "UTF-8 텍스트 파일이 아니어서 편집할 수 없습니다."}
            return {"ok": True, "path": str(p), "name": p.name, "content": content, "size": size}
        except Exception as e:
            logger.debug(f"fs_read 오류: {e}")
            return {"ok": False, "error": str(e)}

    def fs_save(self, path: str, content: str) -> dict:
        """편집기 내용을 파일에 UTF-8 로 저장."""
        try:
            p = Path(path).expanduser().resolve()
            if p.is_dir():
                return {"ok": False, "error": "디렉터리에는 저장할 수 없습니다."}
            # newline="" : 에디터(textarea)의 줄바꿈(\n)을 그대로 보존 (플랫폼 변환 방지)
            p.write_text(content, encoding="utf-8", newline="")
            return {"ok": True, "path": str(p), "size": p.stat().st_size}
        except PermissionError:
            return {"ok": False, "error": "쓰기 권한이 없습니다."}
        except Exception as e:
            logger.debug(f"fs_save 오류: {e}")
            return {"ok": False, "error": str(e)}

    # ─── 콘솔 / 터미널 (하단 CONSOLE 패널) ────────────────────────────────────
    # 로컬 데스크톱 앱의 통합 터미널. JS(terminal.js)가 명령과 현재 디렉터리(cwd)를
    # 보내면 PowerShell 로 실행하고 출력 + 새 cwd 를 돌려준다. cwd 는 프론트가 보관하고
    # 매 호출 전달하므로(서버 무상태) cd / Set-Location 등이 유지된다.

    def term_init(self) -> dict:
        """콘솔 시작 디렉터리 반환."""
        return {"ok": True, "cwd": str(PROJECT_ROOT)}

    def term_run(self, command: str, cwd: str = "") -> dict:
        """PowerShell 로 command 를 실행. {ok, cwd(실행 후), output, error} 반환."""
        try:
            base = Path(cwd) if cwd else PROJECT_ROOT
            if not base.is_dir():
                base = PROJECT_ROOT
        except Exception:
            base = PROJECT_ROOT

        # UTF-8 출력 강제 → 위치 설정 → 사용자 명령 → 마지막에 현재 위치를 마커와 함께 출력
        ps = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "$ErrorActionPreference='Continue'; "
            f"Set-Location -LiteralPath {_ps_quote(str(base))}; "
            f"{command}\n"
            f"Write-Output ('{_TERM_SENTINEL}' + (Get-Location).Path)"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True,
                timeout=_TERM_TIMEOUT,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "cwd": str(base),
                    "error": f"명령 시간 초과 ({_TERM_TIMEOUT}s) — 중단됨"}
        except FileNotFoundError:
            return {"ok": False, "cwd": str(base), "error": "PowerShell 을 찾을 수 없습니다."}
        except Exception as e:
            logger.debug(f"term_run 오류: {e}")
            return {"ok": False, "cwd": str(base), "error": str(e)}

        out = proc.stdout.decode("utf-8", "replace") if proc.stdout else ""
        err = proc.stderr.decode("utf-8", "replace") if proc.stderr else ""

        # 마커 이후 문자열 = 실행 후 cwd. 마커 줄은 출력에서 제거.
        new_cwd = str(base)
        idx = out.rfind(_TERM_SENTINEL)
        if idx != -1:
            tail = out[idx + len(_TERM_SENTINEL):].strip()
            if tail:
                new_cwd = tail.splitlines()[0].strip()
            out = out[:idx].rstrip("\r\n")

        output = out
        if err.strip():
            output = (output + "\n" if output else "") + err.rstrip("\r\n")
        return {"ok": True, "cwd": new_cwd, "output": output}

    # ─── 앱 런처 (SYSTEM 패널 하단 APPS) ──────────────────────────────────────
    def open_app(self, app_id: str) -> dict:
        """런처 버튼 — 등록된 외부 앱 실행.

        현재(pywebview) 단계에선 외부 창으로 띄운다. Qt 이식 후엔 같은 버튼을
        인앱 브라우저 탭 열기로 바꾸면 된다(_APPS 와 static/apps.js 만 유지).
        """
        candidates = _APPS.get(str(app_id))
        if not candidates:
            return {"ok": False, "error": f"등록되지 않은 앱: {app_id}"}
        for path in candidates:
            try:
                if Path(path).exists():
                    subprocess.Popen([path])
                    return {"ok": True, "launched": path}
            except Exception as e:
                logger.debug("open_app 후보 실패 (%s): %s", path, e)
        # 경로를 못 찾으면 셸 start 폴백 (PATH 등록 시 동작)
        try:
            subprocess.Popen(f'start "" {app_id}', shell=True)
            return {"ok": True, "launched": app_id}
        except Exception as e:
            logger.debug("open_app 폴백 실패: %s", e)
            return {"ok": False, "error": str(e)}

    def open_url_external(self, url: str) -> dict:
        """URL 을 외부 실제 Chrome 으로 연다.

        인앱 QtWebEngine 이 크래시하는 무거운 사이트(예: 유튜브)를 안정적으로 보기 위함.
        Chrome 경로를 못 찾으면 OS 기본 브라우저로 폴백.
        """
        u = str(url or "").strip()
        if not u:
            return {"ok": False, "error": "빈 URL"}
        for path in _APPS.get("chrome", []):
            try:
                if Path(path).exists():
                    subprocess.Popen([path, u])
                    return {"ok": True, "launched": path}
            except Exception as e:
                logger.debug("open_url_external 후보 실패 (%s): %s", path, e)
        try:
            subprocess.Popen(f'start "" "{u}"', shell=True)   # OS 기본 브라우저
            return {"ok": True}
        except Exception as e:
            logger.debug("open_url_external 폴백 실패: %s", e)
            return {"ok": False, "error": str(e)}


class JarvisWebGUI:
    """
    JARVIS 메인 GUI - pywebview 기반 카카오톡 스타일 채팅 UI.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 on_started: Optional[Callable] = None,
                 single_mode: bool = False):
        self.config = config or {}

        # webview 루프가 시작된 직후 (별도 스레드에서) 호출되는 콜백.
        # 로딩 화면 코디네이터(run.py)가 두 UI 동시 표시를 처리한다.
        self._on_started = on_started

        # 싱글모니터(토글) 모드 — 채팅 헤더에 "대시보드" 전환 버튼을 노출한다.
        self._single_mode = single_mode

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
                background_color='#030C12',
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
            # 페이지 DOM 로드 완료 — JS 의 on_ready() 호출에 의존하지 않는 네이티브 신호.
            # on_ready 가 (네이버 지도 로드 실패 등으로) 안 와도 준비 완료를 보장한다.
            self._webview_window.events.loaded += self._on_page_loaded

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

        # pywebview는 반드시 메인 스레드에서 실행.
        # func 인자는 GUI 루프 시작 직후 별도 스레드에서 호출됨 → 로딩 코디네이터 구동.
        webview.start(self._on_webview_started, debug=False)

    def _on_webview_started(self):
        """webview GUI 루프 시작 직후 호출 (pywebview 가 별도 스레드에서 실행).

        로딩 화면 코디네이터를 구동해 Main UI / Second UI 가 모두 준비되면
        두 UI 를 동시에 표시한다. 코디네이터가 없거나 실패하면, 로딩 화면에
        영원히 갇히지 않도록 webview 준비 후 단독으로 로딩을 해제한다.
        """
        if self._on_started is not None:
            try:
                self._on_started()
                return
            except Exception as e:
                logger.error(f"로딩 코디네이터 실행 오류 — 단독 로딩 해제로 폴백: {e}")
        # 폴백: webview JS 준비를 기다린 뒤 로딩 화면 해제
        self._webview_ready.wait(timeout=30)
        self.hide_loading()

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        """Main UI(webview JS) 가 on_ready 를 호출했는지 대기. 준비되면 True."""
        return self._webview_ready.wait(timeout)

    def hide_loading(self):
        """로딩 오버레이를 숨겨 Main UI(채팅) 화면을 표시한다.

        준비 신호(on_ready/loaded)가 안 와도 강제로 숨길 수 있어야 하므로 _call_js 의
        큐잉 게이트를 거치지 않고 직접 평가한다 (페이지는 이미 로드된 시점).
        """
        self._eval_js("hideLoadingScreen()")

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

    def hide_main(self):
        """싱글모니터 토글: Main UI(webview) 창을 숨긴다 (대시보드 표시 시)."""
        try:
            if self._webview_window:
                self._webview_window.hide()
        except Exception as e:
            logger.debug(f"webview hide 오류: {e}")

    def show_main(self):
        """싱글모니터 토글: Main UI(webview) 창을 다시 표시한다 (채팅 복귀)."""
        try:
            if self._webview_window:
                self._webview_window.show()
        except Exception as e:
            logger.debug(f"webview show 오류: {e}")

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

    def _on_page_loaded(self, *args):
        """pywebview 의 네이티브 'loaded' 이벤트 - 페이지 DOM 로드 완료.

        JS 의 on_ready() 호출과 무관하게 준비 완료를 보장하는 경로.
        (둘 중 먼저 도달한 쪽이 _webview_ready 를 set; _on_webview_ready 는 멱등)
        """
        logger.info("webview 페이지 로드 완료 (native loaded 이벤트)")
        self._on_webview_ready()

    def _on_webview_ready(self):
        """준비 완료 처리 - 큐에 쌓인 JS 플러시. JS on_ready() / native loaded 둘 다 호출 가능(멱등)."""
        already = self._webview_ready.is_set()
        self._webview_ready.set()
        with self._js_queue_lock:
            queue = list(self._js_queue)
            self._js_queue.clear()
        for js in queue:
            self._eval_js(js)
        if already:
            return   # 이미 준비됨 — 아래 1회성 작업 중복 실행 방지
        logger.info("Main UI 준비 완료 — 대기 큐 %d건 플러시", len(queue))
        # 싱글모니터: 채팅 헤더에 "대시보드" 전환 버튼 노출
        if self._single_mode:
            self._eval_js("setSingleMonitorMode(true)")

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

    def set_character(self, preset: Dict[str, Any]):
        """화면 캐릭터 프리셋 전환(이미지 베이스/이름/표정). preset 은 dict."""
        try:
            payload = json.dumps(preset, ensure_ascii=False)
        except Exception as e:
            logger.warning("set_character: preset 직렬화 불가 — 무시: %s", e)
            return
        self._call_js(f"setCharacter({payload})")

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


def _safe_is_dir(p: Path) -> bool:
    """is_dir() 호출이 권한/링크 문제로 예외를 던져도 False 로 흡수."""
    try:
        return p.is_dir()
    except OSError:
        return False


def _ps_quote(s: str) -> str:
    """PowerShell 작은따옴표 리터럴로 안전하게 감싼다 ('' = 내부 ')."""
    return "'" + s.replace("'", "''") + "'"
