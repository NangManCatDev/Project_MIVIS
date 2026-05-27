"""
[PoC — throwaway] PyQt5 + QtWebEngine 로 메인 UI 이식 가능성 검증.

검증 3가지:
  1) 현재 main/static/index.html(eDEX UI) 이 QtWebEngine 에서 렌더되나
  2) QWebChannel 브리지 + window.pywebview shim 으로 기존 프론트(파일탐색/콘솔)가 도나
  3) 유튜브를 탭 안에서 실제로 띄우나 (마이그레이션의 목표)

본 앱은 건드리지 않음. 실행:
  python _poc_qt_browser.py           # 창 띄우고 직접 클릭/사용
  python _poc_qt_browser.py --probe   # 자동 측정 + 스크린샷 후 종료(검증용)
"""
import sys
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from PyQt5.QtCore import Qt, QUrl, QTimer, QFile, QIODevice, QObject, pyqtSlot
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QStackedWidget,
)
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWebEngineWidgets import (
    QWebEngineView, QWebEngineScript, QWebEngineSettings, QWebEnginePage,
)

from main.webview_gui import JsApi, STATIC_DIR

# fs_* / term_* 는 self._gui 를 안 쓰므로 gui 없이 재사용 가능 (실제 백엔드 그대로).
_api = JsApi(None)


# ── Python ↔ JS 브리지 (실제 마이그레이션에서 pywebview js_api 를 대체할 후보) ──
class Bridge(QObject):
    @pyqtSlot(result='QVariant')
    def term_init(self):
        return _api.term_init()

    @pyqtSlot(str, str, result='QVariant')
    def term_run(self, command, cwd):
        return _api.term_run(command, cwd)

    @pyqtSlot(str, result='QVariant')
    def fs_list(self, path):
        return _api.fs_list(path)

    @pyqtSlot(str, result='QVariant')
    def fs_read(self, path):
        return _api.fs_read(path)

    @pyqtSlot(str, str, result='QVariant')
    def fs_save(self, path, content):
        return _api.fs_save(path, content)

    @pyqtSlot(result=str)
    def get_map_client_id(self):
        return ""

    # gui 의존 메서드들은 PoC 에선 no-op (AttributeError 방지 — JsApi 로 위임 안 함)
    @pyqtSlot()
    def on_ready(self): pass
    @pyqtSlot(str)
    def on_send_message(self, text): pass
    @pyqtSlot()
    def on_voice_toggle(self): pass
    @pyqtSlot()
    def on_reset(self): pass
    @pyqtSlot()
    def on_open_bdi_debug(self): pass
    @pyqtSlot()
    def on_open_settings(self): pass
    @pyqtSlot()
    def on_exit(self): pass
    @pyqtSlot()
    def on_toggle_view(self): pass


def _qwebchannel_js() -> str:
    f = QFile(":/qtwebchannel/qwebchannel.js")
    if not f.open(QIODevice.ReadOnly):
        return ""
    try:
        return bytes(f.readAll()).decode("utf-8", errors="replace")
    finally:
        f.close()


# QWebChannel 의 bridge(콜백 방식)를 pywebview.api(Promise 방식)로 감싸는 shim.
# 기존 프론트(chat.js/fs_browser.js/terminal.js)가 코드 수정 없이 그대로 동작.
SHIM_JS = """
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
      var methods = ['on_ready','get_map_client_id','on_send_message','on_voice_toggle',
        'on_reset','on_open_bdi_debug','on_open_settings','on_exit','on_toggle_view',
        'fs_list','fs_read','fs_save','term_init','term_run'];
      var api = {};
      methods.forEach(function (m) { api[m] = wrap(m); });
      window.pywebview = { api: api };
      console.log('[poc] window.pywebview shim ready (QWebChannel)');
    });
  }
  connect();
})();
"""


class _LoggingPage(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):  # type: ignore[override]
        print(f"[js] {message}  ({(source or '').rsplit('/', 1)[-1]}:{line})")


def make_main_ui_view() -> QWebEngineView:
    view = QWebEngineView()
    view.setPage(_LoggingPage(view))
    page = view.page()

    bridge = Bridge()
    channel = QWebChannel(page)
    channel.registerObject("bridge", bridge)
    page.setWebChannel(channel)
    # GC 방지로 참조 보관
    view._bridge = bridge
    view._channel = channel

    for name, src in (("qwebchannel.js", _qwebchannel_js()), ("pywebview-shim.js", SHIM_JS)):
        if not src:
            continue
        s = QWebEngineScript()
        s.setName(name)
        s.setSourceCode(src)
        s.setInjectionPoint(QWebEngineScript.DocumentCreation)
        s.setWorldId(QWebEngineScript.MainWorld)
        s.setRunsOnSubFrames(False)
        page.scripts().insert(s)

    view.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, True)
    view.load(QUrl.fromLocalFile(str(STATIC_DIR / "index.html")))
    return view


class Poc(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("JARVIS Qt 이식 PoC")
        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        bar = QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 4)
        btn_main = QPushButton("MAIN UI")
        btn_yt = QPushButton("YouTube")
        btn_g = QPushButton("Google")
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://...  (Enter)")
        btn_go = QPushButton("Go")
        for w in (btn_main, btn_yt, btn_g):
            bar.addWidget(w)
        bar.addWidget(self.url, 1)
        bar.addWidget(btn_go)
        v.addLayout(bar)

        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)

        self.main_view = make_main_ui_view()
        self.browser = QWebEngineView()
        self.stack.addWidget(self.main_view)   # idx 0
        self.stack.addWidget(self.browser)     # idx 1
        self.browser.setUrl(QUrl("https://www.youtube.com"))

        btn_main.clicked.connect(lambda: self.stack.setCurrentIndex(0))
        btn_yt.clicked.connect(lambda: self._open("https://www.youtube.com"))
        btn_g.clicked.connect(lambda: self._open("https://www.google.com"))
        btn_go.clicked.connect(lambda: self._open(self.url.text()))
        self.url.returnPressed.connect(lambda: self._open(self.url.text()))

        self.setCentralWidget(central)
        self.resize(1400, 900)

    def _open(self, u: str):
        u = (u or "").strip()
        if u and not u.startswith(("http://", "https://")):
            u = "https://" + u
        if u:
            self.browser.setUrl(QUrl(u))
        self.stack.setCurrentIndex(1)


def run_probe(win: Poc, app: QApplication):
    results = {}
    screen = app.primaryScreen()

    def grab(path):
        try:
            win.raise_()
            win.activateWindow()
            screen.grabWindow(int(win.winId())).save(path)
            results.setdefault("screens", []).append(path)
        except Exception as e:
            results.setdefault("grab_err", []).append(repr(e))

    def phase1():  # MAIN UI 측정
        p = win.main_view.page()
        p.runJavaScript("(document.getElementById('fs-path')||{}).textContent",
                        lambda v: results.__setitem__("main_fs_path", v))
        p.runJavaScript("document.querySelectorAll('#fs-grid .fs-tile').length",
                        lambda v: results.__setitem__("main_tile_count", v))
        p.runJavaScript("(document.getElementById('edex-clock')||{}).textContent",
                        lambda v: results.__setitem__("main_clock", v))
        p.runJavaScript("!!(window.pywebview&&window.pywebview.api&&window.pywebview.api.fs_list)",
                        lambda v: results.__setitem__("shim_ready", v))
        win.stack.setCurrentIndex(0)
        QTimer.singleShot(500, lambda: grab(str(ROOT / "_poc_main.png")))

    def phase2():  # 유튜브 탭으로
        win._open("https://www.youtube.com")

    def phase3():  # 유튜브 측정 + 캡처
        p = win.browser.page()
        p.runJavaScript("document.title", lambda v: results.__setitem__("yt_title", v))
        p.runJavaScript("location.href", lambda v: results.__setitem__("yt_href", v))
        QTimer.singleShot(600, lambda: grab(str(ROOT / "_poc_youtube.png")))

    def finish():
        (ROOT / "_poc_result.txt").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        app.quit()

    QTimer.singleShot(6000, phase1)
    QTimer.singleShot(7500, phase2)
    QTimer.singleShot(15000, phase3)
    QTimer.singleShot(16800, finish)


def main():
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)   # QtWebEngine 필수, QApplication 생성 전
    app = QApplication(sys.argv)
    win = Poc()
    win.show()
    if "--probe" in sys.argv:
        run_probe(win, app)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
