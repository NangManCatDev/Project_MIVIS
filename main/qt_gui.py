"""
JarvisQtGUI — PyQt5 + QtWebEngine 기반 메인 GUI.

pywebview 기반 JarvisWebGUI 의 **drop-in 대체**다. 동일한 public 인터페이스를 제공해
app.py 가 코드 변경 없이 사용할 수 있다(생성자/initialize/register_callback/run/
wait_ready/hide_loading/close/hide_main/show_main/add_*_message/set_*/clear_conversation/
open_settings_window/root).

## 왜 Qt 인가
WebView2(pywebview)는 HTML 페이지 안에 임의 사이트를 못 끼운다(iframe = X-Frame-Options).
QtWebEngine(QWebEngineView)은 별도 web-contents 위젯이라 구글/유튜브 등 임의 사이트를
"인앱 브라우저 탭"으로 띄울 수 있다(visualize_screen 의 VRM 이 이미 QtWebEngine 사용 중).
→ 메인 UI 를 Qt 로 호스팅하면 중앙 셸에 진짜 브라우저 탭을 만들 수 있다.

## 구조
- main/static/index.html 을 QWebEngineView 로 로드 (HTML/CSS/JS 무수정 재사용)
- QWebChannel 로 JS↔Py 브리지. 기존 JsApi 로직을 그대로 재사용하고, QWebChannel 노출용
  pyqtSlot 래퍼(_QtBridge)로 위임한다.
- 페이지에는 qwebchannel.js + 얇은 shim 을 주입해 `window.pywebview.api.*` 를 그대로
  쓸 수 있게 한다(PoC 에서 검증).
- 설정/BDI 디버그 다이얼로그는 기존 Tkinter 를 쓰기 위해 데몬 스레드에서 Tk root 유지.
- 워커 스레드 → GUI 스레드 runJavaScript 는 Qt 시그널(QueuedConnection)로 마샬링.

(브라우저 탭 자체는 후속 단계 — 이 모듈은 메인 UI + 브리지 호스팅까지.)
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import tkinter as tk
import uuid
from typing import Any, Callable, Dict, Optional

# 유튜브 등 영상 사이트 렌더 시 QtWebEngine 이 이 PC GPU 에서 크래시 → 하드웨어 영상
# 디코딩만 끈다(GPU 합성은 유지 → 화면은 정상, 영상은 소프트웨어 디코딩). QtWebEngine
# 초기화(첫 QApplication/QWebEngineView) 전에 설정해야 적용된다.
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-accelerated-video-decode")

from PyQt5.QtCore import (
    Qt, QUrl, QFile, QIODevice, QObject, QTimer, pyqtSignal, pyqtSlot,
)
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QApplication, QMainWindow, QWidget
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWebEngineWidgets import (
    QWebEnginePage, QWebEngineScript, QWebEngineSettings, QWebEngineView,
)

from .gui import SettingsWindow
from .webview_gui import JsApi, STATIC_DIR, _js_str

logger = logging.getLogger(__name__)


# JS 가 호출하는 pywebview API 전체 — shim 이 이 이름들로 window.pywebview.api 를 구성.
_API_METHODS = [
    "on_ready", "get_map_client_id", "on_send_message", "on_voice_toggle",
    "on_reset", "on_open_bdi_debug", "on_open_settings", "on_exit", "on_toggle_view",
    "fs_list", "fs_read", "fs_save", "term_init", "term_run", "open_app", "open_url_external",
    # 인앱 브라우저 탭 (Qt 백엔드 전용 — pywebview 에선 미노출 → apps.js 가 외부 실행 폴백)
    "browser_open", "browser_navigate", "browser_close", "browser_set_active",
    "browser_set_rect", "browser_back", "browser_forward", "browser_reload",
]


def _qwebchannel_js() -> str:
    """PyQt5 qrc 에 내장된 qwebchannel.js 소스 (페이지에 주입용)."""
    f = QFile(":/qtwebchannel/qwebchannel.js")
    if not f.open(QIODevice.ReadOnly):
        logger.warning("qwebchannel.js 를 qrc 에서 읽을 수 없음 — 브리지 비활성")
        return ""
    try:
        return bytes(f.readAll()).decode("utf-8", errors="replace")
    finally:
        f.close()


# QWebChannel bridge(콜백 방식) → window.pywebview.api(Promise 방식) shim.
# 기존 프론트(chat.js/fs_browser.js/terminal.js/apps.js)가 코드 수정 없이 그대로 동작.
_SHIM_JS = """
(function () {
  function connect() {
    if (typeof QWebChannel === 'undefined' || typeof qt === 'undefined' || !qt.webChannelTransport) {
      return setTimeout(connect, 20);
    }
    new QWebChannel(qt.webChannelTransport, function (channel) {
      var b = channel.objects.bridge;
      function wrap(name) {
        return function () {
          var args = Array.prototype.slice.call(arguments);
          return new Promise(function (resolve) {
            b[name].apply(b, args.concat([function (ret) { resolve(ret); }]));
          });
        };
      }
      var methods = __METHODS__;
      var api = {};
      methods.forEach(function (m) { api[m] = wrap(m); });
      window.pywebview = { api: api };
    });
  }
  connect();
})();
""".replace("__METHODS__", json.dumps(_API_METHODS))


class _QtBridge(QObject):
    """QWebChannel 로 노출되는 브리지 — 기존 JsApi 인스턴스에 위임."""

    def __init__(self, api: JsApi, gui: "JarvisQtGUI"):
        super().__init__()
        self._a = api
        self._gui = gui

    @pyqtSlot()
    def on_ready(self): self._a.on_ready()
    @pyqtSlot(str)
    def on_send_message(self, text): self._a.on_send_message(text)
    @pyqtSlot()
    def on_voice_toggle(self): self._a.on_voice_toggle()
    @pyqtSlot()
    def on_reset(self): self._a.on_reset()
    @pyqtSlot()
    def on_open_bdi_debug(self): self._a.on_open_bdi_debug()
    @pyqtSlot()
    def on_open_settings(self): self._a.on_open_settings()
    @pyqtSlot()
    def on_exit(self): self._a.on_exit()
    @pyqtSlot()
    def on_toggle_view(self): self._a.on_toggle_view()
    @pyqtSlot(result=str)
    def get_map_client_id(self): return self._a.get_map_client_id()
    @pyqtSlot(str, result='QVariant')
    def fs_list(self, path): return self._a.fs_list(path)
    @pyqtSlot(str, result='QVariant')
    def fs_read(self, path): return self._a.fs_read(path)
    @pyqtSlot(str, str, result='QVariant')
    def fs_save(self, path, content): return self._a.fs_save(path, content)
    @pyqtSlot(result='QVariant')
    def term_init(self): return self._a.term_init()
    @pyqtSlot(str, str, result='QVariant')
    def term_run(self, command, cwd): return self._a.term_run(command, cwd)
    @pyqtSlot(str, result='QVariant')
    def open_app(self, app_id): return self._a.open_app(app_id)
    @pyqtSlot(str, result='QVariant')
    def open_url_external(self, url): return self._a.open_url_external(url)

    # ── 인앱 브라우저 탭 (GUI 스레드에서 위젯 직접 조작) ──
    @pyqtSlot(str, str)
    def browser_open(self, tab_id, url): self._gui._browser_open(tab_id, url)
    @pyqtSlot(str, str)
    def browser_navigate(self, tab_id, url): self._gui._browser_navigate(tab_id, url)
    @pyqtSlot(str)
    def browser_close(self, tab_id): self._gui._browser_close(tab_id)
    @pyqtSlot(str)
    def browser_set_active(self, tab_id): self._gui._browser_set_active(tab_id)
    @pyqtSlot(float, float, float, float)
    def browser_set_rect(self, x, y, w, h): self._gui._browser_set_rect(x, y, w, h)
    @pyqtSlot(str)
    def browser_back(self, tab_id): self._gui._browser_nav(tab_id, "back")
    @pyqtSlot(str)
    def browser_forward(self, tab_id): self._gui._browser_nav(tab_id, "forward")
    @pyqtSlot(str)
    def browser_reload(self, tab_id): self._gui._browser_nav(tab_id, "reload")


class _Marshal(QObject):
    """워커 스레드 → GUI 스레드 마샬링용 시그널 (QueuedConnection)."""
    evalReq = pyqtSignal(str)
    closeReq = pyqtSignal()
    hideReq = pyqtSignal()
    showReq = pyqtSignal()


class _KioskWindow(QMainWindow):
    """EXIT 버튼 정상 흐름 외의 창 닫기를 차단(키오스크). close() 가 _exit_requested 를 켠다."""

    def __init__(self, gui: "JarvisQtGUI"):
        super().__init__()
        self._gui = gui

    def closeEvent(self, ev):  # type: ignore[override]
        if getattr(self._gui, "_exit_requested", False):
            ev.accept()
        else:
            logger.info("창 닫기 시도 차단 — EXIT 버튼으로만 종료 가능")
            ev.ignore()


class _Stage(QWidget):
    """중앙 컨테이너 — 메인 webview 와 브라우저 webview 들을 형제로 겹쳐 둔다.
    리사이즈 시 메인 view 를 가득 채우고 활성 브라우저 view 위치를 갱신한다.
    """

    def __init__(self, gui: "JarvisQtGUI"):
        super().__init__()
        self._gui = gui

    def resizeEvent(self, ev):  # type: ignore[override]
        try:
            self._gui._on_stage_resize()
        except Exception:
            pass
        super().resizeEvent(ev)


# 인앱 QtWebEngine 이 크래시하는 무거운 사이트(부분일치 키워드) → 외부 실제 Chrome.
_EXTERNAL_KEYWORDS = ("youtube", "youtu.be")


class _BrowserPage(QWebEnginePage):
    """브라우저 탭 페이지 — 주소창/링크/리다이렉트 어느 경로로든 유튜브 등에 진입하려 하면
    인앱 네비게이션을 막고(크래시 방지) 외부 Chrome 으로 연다. (진짜 크래시 방어선)"""

    def __init__(self, gui: "JarvisQtGUI", parent=None):
        super().__init__(parent)
        self._gui = gui

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):  # type: ignore[override]
        try:
            u = url.toString()
            if is_main_frame and any(k in u.lower() for k in _EXTERNAL_KEYWORDS):
                if self._gui._api is not None:
                    self._gui._api.open_url_external(u)
                return False   # 인앱 진입 차단
        except Exception:
            pass
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)


class JarvisQtGUI:
    """JarvisWebGUI 와 동일 인터페이스의 Qt/QtWebEngine 구현."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 on_started: Optional[Callable] = None,
                 single_mode: bool = False):
        self.config = config or {}
        self._on_started = on_started
        self._single_mode = single_mode

        self.callbacks: Dict[str, Callable] = {}
        self.is_listening = False
        self.is_thinking = False

        # 준비/큐잉 (JarvisWebGUI 와 동일 의미)
        self._webview_ready = threading.Event()
        self._js_queue: list = []
        self._js_queue_lock = threading.Lock()
        self._streaming_id: Optional[str] = None
        self._exit_requested = False

        # Tk (다이얼로그 전용, 데몬 스레드)
        self.root: Optional[tk.Tk] = None
        self._tk_queue: queue.Queue = queue.Queue()
        self._tk_root_ready = threading.Event()

        # Qt 객체
        self._app: Optional[QApplication] = None
        self._win: Optional[_KioskWindow] = None
        self._stage: Optional[_Stage] = None
        self._view: Optional[QWebEngineView] = None
        self._page: Optional[QWebEnginePage] = None
        self._bridge: Optional[_QtBridge] = None
        self._channel: Optional[QWebChannel] = None
        self._marshal: Optional[_Marshal] = None
        self._api: Optional[JsApi] = None   # 브라우저 페이지의 외부 라우팅에서 재사용

        # 인앱 브라우저 탭: tab_id -> QWebEngineView, 활성 탭, 슬롯 rect(CSS px), 로드완료 집합
        self._browser_views: Dict[str, QWebEngineView] = {}
        self._browser_active: Optional[str] = None
        self._browser_rect: Optional[tuple] = None
        self._browser_loaded: set = set()

    # ─── 생명주기 ─────────────────────────────────────────────────────────────
    def initialize(self) -> bool:
        try:
            # QtWebEngine 필수 — QApplication 생성 전에 설정.
            QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
            self._app = QApplication.instance() or QApplication([])

            self._marshal = _Marshal()
            self._marshal.evalReq.connect(self._do_eval, Qt.QueuedConnection)
            self._marshal.closeReq.connect(self._do_close, Qt.QueuedConnection)
            self._marshal.hideReq.connect(self._do_hide, Qt.QueuedConnection)
            self._marshal.showReq.connect(self._do_show, Qt.QueuedConnection)

            self._win = _KioskWindow(self)
            self._win.setWindowTitle("JARVIS - Just A Rather Very Intelligent System")

            # 중앙 컨테이너에 메인 view + (후속) 브라우저 view 들을 형제로 겹친다.
            self._stage = _Stage(self)
            self._win.setCentralWidget(self._stage)
            self._view = QWebEngineView(self._stage)
            self._page = QWebEnginePage(self._view)
            self._view.setPage(self._page)
            self._page.setBackgroundColor(QColor("#030C12"))   # 초기 흰 플래시 방지(다크)
            self._view.setGeometry(0, 0, self._stage.width(), self._stage.height())

            self._page.loadFinished.connect(self._on_page_loaded)

            s = self._view.settings()
            s.setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, True)
            s.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)

            # ── QWebChannel + shim ──
            api = JsApi(self)               # fs/term/open_app/on_* 로직 그대로 재사용
            self._api = api
            self._bridge = _QtBridge(api, self)
            self._channel = QWebChannel(self._page)
            self._channel.registerObject("bridge", self._bridge)
            self._page.setWebChannel(self._channel)
            for name, src in (("qwebchannel.js", _qwebchannel_js()), ("pywebview-shim.js", _SHIM_JS)):
                if not src:
                    continue
                sc = QWebEngineScript()
                sc.setName(name)
                sc.setSourceCode(src)
                sc.setInjectionPoint(QWebEngineScript.DocumentCreation)
                sc.setWorldId(QWebEngineScript.MainWorld)
                sc.setRunsOnSubFrames(False)
                self._page.scripts().insert(sc)

            self._view.load(QUrl.fromLocalFile(str(STATIC_DIR / "index.html")))
            return True
        except Exception as e:
            logger.error(f"QtGUI 초기화 실패: {e}")
            return False

    def run(self):
        """메인 스레드 blocking. Tk 다이얼로그 스레드 + 로딩 코디네이터 구동 후 Qt 루프."""
        tk_thread = threading.Thread(target=self._tk_mainloop, daemon=True)
        tk_thread.start()
        self._tk_root_ready.wait(timeout=5)

        self._show_fullscreen()

        if self._on_started is not None:
            threading.Thread(target=self._run_coordinator, daemon=True).start()

        self._app.exec_()

    def _run_coordinator(self):
        try:
            self._on_started()
        except Exception as e:
            logger.error(f"로딩 코디네이터 오류 — 단독 로딩 해제로 폴백: {e}")
            self._webview_ready.wait(timeout=30)
            self.hide_loading()

    def _show_fullscreen(self):
        try:
            screens = self._app.screens()
            idx = int(self.config.get("ui", {}).get("main_display", 0))
            target = screens[idx] if 0 <= idx < len(screens) else (screens[0] if screens else None)
            if target is not None:
                self._win.move(target.geometry().topLeft())
        except Exception as e:
            logger.debug(f"메인 디스플레이 지정 실패(primary 폴백): {e}")
        self._win.showFullScreen()

    # ─── 준비 / JS 평가 (스레드 안전) ─────────────────────────────────────────
    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        return self._webview_ready.wait(timeout)

    def _on_page_loaded(self, *_args):
        logger.info("Qt 페이지 로드 완료")
        self._on_webview_ready()

    def _on_webview_ready(self):
        already = self._webview_ready.is_set()
        self._webview_ready.set()
        with self._js_queue_lock:
            pending = list(self._js_queue)
            self._js_queue.clear()
        for js in pending:
            self._eval_js(js)
        if already:
            return
        logger.info("Main UI 준비 완료 — 대기 큐 %d건 플러시", len(pending))
        if self._single_mode:
            self._eval_js("setSingleMonitorMode(true)")

    def _call_js(self, js: str):
        if self._webview_ready.is_set():
            self._eval_js(js)
        else:
            with self._js_queue_lock:
                self._js_queue.append(js)

    def _eval_js(self, js: str):
        try:
            if self._marshal is not None:
                self._marshal.evalReq.emit(js)   # GUI 스레드로 마샬링
        except Exception as e:
            logger.debug(f"evalReq emit 오류: {e}")

    def _do_eval(self, js: str):   # GUI 스레드
        try:
            if self._page is not None:
                self._page.runJavaScript(js)
        except Exception as e:
            logger.debug(f"runJavaScript 오류: {e}")

    def hide_loading(self):
        self._eval_js("hideLoadingScreen()")

    # ─── 창 제어 (스레드 안전) ─────────────────────────────────────────────────
    def close(self):
        self._exit_requested = True
        if self._marshal is not None:
            self._marshal.closeReq.emit()

    def _do_close(self):   # GUI 스레드
        try:
            if self._win:
                self._win.close()
        except Exception:
            pass
        try:
            if self.root:
                self.root.quit()
        except Exception:
            pass
        try:
            if self._app:
                self._app.quit()
        except Exception:
            pass

    def hide_main(self):
        if self._marshal is not None:
            self._marshal.hideReq.emit()

    def _do_hide(self):
        try:
            if self._win:
                self._win.hide()
        except Exception as e:
            logger.debug(f"hide 오류: {e}")

    def show_main(self):
        if self._marshal is not None:
            self._marshal.showReq.emit()

    def _do_show(self):
        try:
            if self._win:
                self._win.showFullScreen()
                self._win.raise_()
                self._win.activateWindow()
        except Exception as e:
            logger.debug(f"show 오류: {e}")

    # ─── 인앱 브라우저 탭 (모두 GUI 스레드: 브리지 슬롯/resizeEvent) ────────────
    def _on_stage_resize(self):
        if self._view is not None and self._stage is not None:
            self._view.setGeometry(0, 0, self._stage.width(), self._stage.height())
        if self._browser_active and self._browser_active in self._browser_views:
            self._place(self._browser_views[self._browser_active])

    def _place(self, view: QWebEngineView):
        if self._browser_rect:
            x, y, w, h = self._browser_rect
            view.setGeometry(int(x), int(y), max(1, int(w)), max(1, int(h)))

    def _browser_open(self, tab_id: str, url: str):
        if tab_id in self._browser_views:
            self._browser_navigate(tab_id, url)
            return
        v = QWebEngineView(self._stage)
        v.setPage(_BrowserPage(self, v))      # 유튜브 등 외부 라우팅 + 인앱 진입 차단(크래시 방지)
        v.setVisible(False)
        try:
            v.page().setBackgroundColor(QColor("#04131B"))   # 로드 전 다크 — 흰 깜빡임 방지
            v.settings().setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        except Exception:
            pass
        v.titleChanged.connect(
            lambda t, tid=tab_id: self._call_js(f"setBrowserTabTitle({_js_str(tid)}, {_js_str(t)})"))
        v.urlChanged.connect(
            lambda u, tid=tab_id: self._call_js(f"setBrowserTabUrl({_js_str(tid)}, {_js_str(u.toString())})"))
        # 첫 페인트 전 빈 흰 화면 깜빡임 방지 — 로드 완료 후에만 표시(그동안 다크 슬롯이 보임).
        v.loadFinished.connect(lambda _ok, tid=tab_id: self._on_browser_loaded(tid))
        self._browser_views[tab_id] = v
        v.load(QUrl(url or "about:blank"))

    def _on_browser_loaded(self, tab_id: str):
        self._browser_loaded.add(tab_id)
        if self._browser_active == tab_id:
            self._reveal(tab_id)

    def _reveal(self, tab_id: str):
        v = self._browser_views.get(tab_id)
        if v is None:
            return
        self._place(v)
        v.show()
        v.raise_()

    def _reveal_fallback(self, tab_id: str):
        # 로드가 끝내 안 끝나도(스트리밍 등) 일정 시간 후엔 표시.
        if self._browser_active == tab_id and tab_id in self._browser_views:
            self._reveal(tab_id)

    def _browser_navigate(self, tab_id: str, url: str):
        v = self._browser_views.get(tab_id)
        if v is not None and url:
            v.load(QUrl(url))

    def _browser_close(self, tab_id: str):
        v = self._browser_views.pop(tab_id, None)
        self._browser_loaded.discard(tab_id)
        if v is not None:
            v.hide()
            v.deleteLater()
        if self._browser_active == tab_id:
            self._browser_active = None

    def _browser_set_active(self, tab_id: str):
        self._browser_active = tab_id or None
        for tid, v in self._browser_views.items():
            if tid == self._browser_active:
                if tid in self._browser_loaded:
                    self._reveal(tid)            # 이미 로드됨 → 즉시 표시
                else:
                    v.hide()                     # 로드 전 → 다크 슬롯 유지, 로드 후 표시
                    QTimer.singleShot(1500, lambda t=tid: self._reveal_fallback(t))
            else:
                v.hide()

    def _browser_set_rect(self, x: float, y: float, w: float, h: float):
        self._browser_rect = (x, y, w, h)
        if self._browser_active and self._browser_active in self._browser_views:
            self._place(self._browser_views[self._browser_active])

    def _browser_nav(self, tab_id: str, action: str):
        v = self._browser_views.get(tab_id)
        if v is None:
            return
        if action == "back":
            v.back()
        elif action == "forward":
            v.forward()
        elif action == "reload":
            v.reload()

    # ─── Tk 다이얼로그 스레드 (JarvisWebGUI 와 동일) ──────────────────────────
    def _tk_mainloop(self):
        try:
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("JARVIS Dialogs")
            self.root.protocol("WM_DELETE_WINDOW", self.close)
            self._poll_tk_queue()
            self._tk_root_ready.set()
            self.root.mainloop()
        except Exception as e:
            logger.error(f"Tk mainloop 오류: {e}")
            self._tk_root_ready.set()

    def _poll_tk_queue(self):
        try:
            while not self._tk_queue.empty():
                func = self._tk_queue.get_nowait()
                func()
        except queue.Empty:
            pass
        except Exception as e:
            logger.error(f"Tk 큐 콜백 오류: {e}")
        finally:
            if self.root:
                try:
                    self.root.after(100, self._poll_tk_queue)
                except Exception:
                    pass

    def run_on_tk_thread(self, func: Callable):
        self._tk_queue.put(func)

    # ─── 메시지 / 상태 API (Py → JS) ──────────────────────────────────────────
    def add_user_message(self, message: str):
        self._call_js(f"addUserMessage({_js_str(message)})")

    def add_jarvis_message(self, message: str):
        self._call_js(f"addJarvisMessage({_js_str(message)})")

    def start_jarvis_message_streaming(self):
        msg_id = str(uuid.uuid4())[:8]
        self._streaming_id = msg_id
        self._call_js(f"startJarvisStreaming({_js_str(msg_id)})")

    def append_to_last_message(self, text: str):
        if self._streaming_id is None:
            return
        self._call_js(f"appendToStreaming({_js_str(self._streaming_id)}, {_js_str(text)})")

    def finish_last_message(self):
        if self._streaming_id is None:
            return
        self._call_js(f"finishStreaming({_js_str(self._streaming_id)})")
        self._streaming_id = None

    def set_thinking(self, is_thinking: bool):
        self.is_thinking = is_thinking
        self._call_js(f"setThinking({'true' if is_thinking else 'false'})")

    def set_listening(self, is_listening: bool):
        self.is_listening = is_listening
        self._call_js(f"setListening({'true' if is_listening else 'false'})")

    def clear_conversation(self):
        self._call_js("clearConversation()")
        self.add_jarvis_message("대화가 초기화되었습니다. 무엇을 도와드릴까요?")

    # ─── 설정 창 / 콜백 ────────────────────────────────────────────────────────
    def open_settings_window(self, current_config: Dict[str, Any],
                             on_save: Callable[[Dict[str, Any]], None]):
        def _open():
            try:
                SettingsWindow(self.root, current_config, on_save)
            except Exception as e:
                logger.error(f"설정 창 오류: {e}")
        self.run_on_tk_thread(_open)

    def register_callback(self, event: str, callback: Callable):
        self.callbacks[event] = callback
