"""
JARVIS 메인 런처 (Electron).

run.py 는 다음 컴포넌트를 동시에 기동한다:
  1. Electron 메인 UI (electron_poc) — 풀스크린 키오스크. Electron(main.js)이 자체적으로
     JARVIS WS 백엔드(JarvisApp + ws_gui, :8137)를 spawn 한다 → 채팅/LLM/음성 +
     인앱 브라우저(<webview>) + 파일탐색 + 콘솔.
  2. visualize_screen (PyQt5) — 보조 IoT 대시보드, 지정 모니터 풀스크린 (multiprocessing
     서브프로세스, best-effort).
  3. BDI_edu (uvicorn) — EDU Chat iframe 의 백엔드 (subprocess.Popen, port 8000, best-effort).

각 보조 컴포넌트는 자체 이벤트 루프를 가지므로 격리된 프로세스로 띄운다.
Electron 창이 닫히면(또는 EXIT) 보조 컴포넌트까지 정리한다.

(과거 pywebview 를 이 프로세스에서 직접 기동하던 경로는 Electron 이식 후 제거됨 — git 이력 참조.
 별도였던 run_electron.py 가 이 파일로 통합되었다.)

실행:  python run.py
"""
from __future__ import annotations

import importlib.util
import json
import logging
import multiprocessing as mp
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path


log = logging.getLogger(__name__)

ROOT          = Path(__file__).resolve().parent
VISUALIZE_DIR = ROOT / "visualize_screen"
BDI_EDU_DIR   = ROOT / "BDI_edu"
ELECTRON_DIR  = ROOT / "electron_poc"
CONFIG_PATH   = ROOT / "config.json"
BDI_EDU_HOST  = "127.0.0.1"
BDI_EDU_PORT  = 8000


# ── Display assignment ──────────────────────────────────────────────────────
# 메인 UI / 보조 UI 를 어느 모니터에 띄울지는 **설정 다이얼로그의 "UI 설정"**
# 섹션에서 변경한다 (config.json 의 ui.main_display / ui.visualize_display).
# 환경변수 JARVIS_MAIN_DISPLAY / JARVIS_VS_DISPLAY 가 있으면 그 값이 우선.

def _load_display_indices() -> tuple[int, int]:
    """config.json + 환경변수에서 (main, visualize) 디스플레이 인덱스 결정."""
    main_idx, vs_idx = 0, 1   # 기본값: primary / secondary

    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
            ui = cfg.get("ui", {}) if isinstance(cfg, dict) else {}
            main_idx = int(ui.get("main_display", main_idx))
            vs_idx   = int(ui.get("visualize_display", vs_idx))
    except Exception as e:
        log.debug("config.json 디스플레이 설정 읽기 실패 — 기본값 사용: %s", e)

    # 환경변수 오버라이드 (개발자/테스트용)
    env_main = os.environ.get("JARVIS_MAIN_DISPLAY")
    env_vs   = os.environ.get("JARVIS_VS_DISPLAY")
    if env_main is not None:
        try: main_idx = int(env_main)
        except ValueError: pass
    if env_vs is not None:
        try: vs_idx = int(env_vs)
        except ValueError: pass

    return main_idx, vs_idx


MAIN_UI_DISPLAY, VISUALIZE_DISPLAY = _load_display_indices()

# 자식 프로세스 (visualize_screen, BDI_edu) 가 동일 값을 읽도록 환경변수에 전파
os.environ["JARVIS_MAIN_DISPLAY"] = str(MAIN_UI_DISPLAY)
os.environ["JARVIS_VS_DISPLAY"]   = str(VISUALIZE_DISPLAY)
log.info("Display 할당 — main=%d, visualize=%d", MAIN_UI_DISPLAY, VISUALIZE_DISPLAY)


# ── Display mode (dual / single) ─────────────────────────────────────────────
# 모니터가 1개면 Main UI / Second UI 를 둘 다 풀스크린으로 같은 화면에 띄울 수 없으므로
# "토글(전환)" 모드로 동작한다 (한 번에 하나만 표시, 버튼으로 전환).

def _detect_monitor_count() -> int:
    """GUI 툴킷 초기화 없이 OS 레벨 모니터 수를 센다. 알 수 없으면 0."""
    if os.name == "nt":
        try:
            import ctypes
            n = int(ctypes.windll.user32.GetSystemMetrics(80))   # SM_CMONITORS
            if n > 0:
                return n
        except Exception as e:
            log.debug("ctypes 모니터 수 감지 실패: %s", e)
    # Linux/X11 (라즈베리파이 등) — xrandr 의 "connected" 출력 수
    try:
        out = subprocess.run(
            ["xrandr", "--query"], capture_output=True, text=True, timeout=3
        )
        if out.returncode == 0:
            n = sum(1 for line in out.stdout.splitlines()
                    if " connected" in line and " disconnected" not in line)
            if n > 0:
                return n
    except Exception as e:
        log.debug("xrandr 모니터 수 감지 실패: %s", e)
    return 0


def _resolve_display_mode() -> str:
    """'dual' 또는 'single' 을 결정.

    우선순위: 환경변수 JARVIS_DISPLAY_MODE > config(ui.display_mode: auto/dual/single)
              > 자동감지(모니터 수) > dual 폴백(현행 동작 보존).
    """
    # 1) 환경변수 — 자식 프로세스가 부모의 결정을 그대로 따르도록 함
    env_mode = os.environ.get("JARVIS_DISPLAY_MODE", "").strip().lower()
    if env_mode in ("single", "dual"):
        return env_mode

    # 2) config.json 의 ui.display_mode (auto/dual/single)
    cfg_mode = "auto"
    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
            ui = cfg.get("ui", {}) if isinstance(cfg, dict) else {}
            cfg_mode = str(ui.get("display_mode", "auto")).strip().lower()
    except Exception as e:
        log.debug("config.json display_mode 읽기 실패 — auto: %s", e)
    if cfg_mode in ("single", "dual"):
        return cfg_mode

    # 3) 자동감지
    count = _detect_monitor_count()
    if count >= 2:
        return "dual"
    if count == 1:
        return "single"

    # 4) 감지 실패 → 안전하게 현행 동작(dual)
    log.warning("모니터 수 감지 실패 — dual 모드로 폴백")
    return "dual"


DISPLAY_MODE = _resolve_display_mode()
os.environ["JARVIS_DISPLAY_MODE"] = DISPLAY_MODE
log.info("Display 모드 — %s", DISPLAY_MODE)


def _patch_qt_target_screen(target_idx: int, ready_event=None, reveal_event=None,
                            single_mode: bool = False, to_vs_queue=None) -> None:
    """QMainWindow.showFullScreen 를 monkey-patch 해서 지정된 스크린에 띄운다.

    visualize_screen/run.py 는 `window.showFullScreen()` 으로 fullscreen 을 호출하는데
    Qt 는 기본적으로 primary 스크린을 사용한다. 호출 직전에 windowHandle()/move() 로
    target screen 을 지정해주면 그 모니터에서 fullscreen 으로 표시된다.

    target_idx 가 범위를 벗어나면 0 (primary) 로 폴백.

    ready_event / reveal_event: 로딩 화면 동기화용 (visualize_screen 코드를 수정하지
    않고 부모와 표시 타이밍을 맞추기 위해 이 hook 을 재사용한다).
      - 최초 showFullScreen 직전에 ready_event.set() → 부모에게 "Second UI 준비됨" 통보
      - 그 후 reveal_event 가 set 될 때까지 블록 → 부모가 Main UI 도 준비됐다고 판단하면
        reveal_event 를 set 하여 두 UI 가 동시에 표시된다.

    single_mode / to_vs_queue: 싱글모니터(토글) 모드용.
      - 최초 표시 시 풀스크린 대신 hide() 로 숨겨 둔다 (대시보드 준비 완료·비표시).
      - to_vs_queue 를 폴링하는 QTimer 를 설치 → 부모가 "show"/"hide" 명령을 보내면
        해당 모니터 풀스크린으로 표시하거나 다시 숨긴다.
    """
    try:
        from PyQt5.QtWidgets import QApplication, QMainWindow
        from PyQt5.QtCore import QTimer
    except Exception:
        return  # PyQt5 가 없으면 그냥 패스

    _orig_show_fullscreen = QMainWindow.showFullScreen
    _state = {"revealed": False}   # 최초 표시 1회만 동기화 (이후 pivot 등은 즉시 통과)

    def _move_to_target(self):
        try:
            screens = QApplication.screens()
            if screens:
                idx = max(0, min(target_idx, len(screens) - 1))
                target = screens[idx]
                # 윈도우 핸들에 스크린 바인딩 (가능할 경우)
                handle = self.windowHandle()
                if handle is not None:
                    try:
                        handle.setScreen(target)
                    except Exception:
                        pass
                # 좌표 이동 후 fullscreen → 해당 모니터에서 풀스크린
                self.move(target.geometry().topLeft())
        except Exception as e:
            print(f"[visualize_screen] 디스플레이 지정 실패 (primary 폴백): {e}")

    def _install_toggle_poller(self):
        """부모(run.py)가 to_vs_queue 로 보내는 show/hide 명령을 Qt 스레드에서 처리."""
        def _poll():
            cmd = None
            try:
                while True:                  # 쌓인 명령은 마지막 것만 적용 (last-wins)
                    cmd = to_vs_queue.get_nowait()
            except Exception:
                pass
            if cmd == "show":
                _move_to_target(self)
                _orig_show_fullscreen(self)
                try:
                    self.raise_()
                    self.activateWindow()
                except Exception:
                    pass
            elif cmd == "hide":
                self.hide()

        timer = QTimer(self)                 # parent=self → GC 방지 + Qt 스레드에서 발화
        timer.timeout.connect(_poll)
        timer.start(120)
        self._jarvis_toggle_timer = timer    # 명시적 참조 보관

    def _do_reveal(self):
        """reveal_event 가 set 되면 실제 표시 (또는 싱글모드면 숨김) + 스플래시 닫기."""
        if single_mode and to_vs_queue is not None:
            # 싱글모니터: 대시보드는 숨김 상태로 두고 토글 명령 폴러를 설치.
            _install_toggle_poller(self)
            self.hide()
        else:
            # 듀얼: 해당 모니터에 풀스크린 표시.
            _move_to_target(self)
            _orig_show_fullscreen(self)
        # 로딩 스플래시(듀얼 모드에서 vs main 이 설치)를 닫는다.
        # QWebEngineView 인 경우 별도 렌더 프로세스를 쓰므로 deleteLater 로 정리.
        splash = getattr(self, "_loading_splash", None)
        if splash is not None:
            try:
                splash.close()
                splash.deleteLater()
            except Exception:
                pass
            self._loading_splash = None

    def _install_reveal_watcher(self):
        """reveal_event 를 QTimer 로 폴링 (블로킹 X → 스플래시 애니메이션 유지).

        부모(run.py 코디네이터)가 두 UI 준비 완료 후 reveal_event 를 set 하면 표시한다.
        안전망: 60초가 지나면 신호가 없어도 표시한다.
        """
        deadline = time.monotonic() + 60.0

        def _check():
            ready = (reveal_event is None or reveal_event.is_set()
                     or time.monotonic() > deadline)
            if ready:
                timer.stop()
                _do_reveal(self)

        timer = QTimer(self)
        timer.timeout.connect(_check)
        timer.start(100)
        self._jarvis_reveal_timer = timer    # 명시적 참조 보관

    def _show_on_target(self):
        _move_to_target(self)

        # ── 최초 표시 1회: 준비 완료 통보 후, 표시는 이벤트 루프(reveal watcher)에 위임 ──
        if not _state["revealed"]:
            _state["revealed"] = True
            if ready_event is not None:
                try:
                    ready_event.set()        # 부모: Second UI 구성 완료
                except Exception:
                    pass
            # 블로킹 대신 QTimer 로 reveal 을 감시 → exec_() 가 돌아 스플래시가 애니메이션됨.
            _install_reveal_watcher(self)
            return None                      # 초기 표시 보류 (스플래시가 화면을 덮음)
        return _orig_show_fullscreen(self)

    QMainWindow.showFullScreen = _show_on_target


def _run_visualize_screen(ipc_queue, shutdown_event=None,
                          ready_event=None, reveal_event=None,
                          single_mode=False, to_vs_queue=None,
                          from_vs_queue=None) -> None:
    """visualize_screen 서브프로세스 진입점.

    Windows multiprocessing 의 spawn 방식은 자식이 메인 모듈을
    재임포트하므로 이 함수는 모듈 최상위에 있어야 한다.

    shutdown_event: 자식의 EXIT 버튼이 set() 하면 부모 watcher 가 webview 를
    닫고 전체 종료를 트리거한다.
    """
    # Windows 에서 PyQt5 가 로드되기 전에 mediapipe 의 native bindings 를
    # 선점해야 _framework_bindings DLL 초기화 충돌이 안 난다.
    # _patch_qt_target_screen() 이 PyQt5 를 import 하기 전에 실행되어야 함.
    if sys.platform == "win32":
        try:
            import mediapipe as _mp_preload  # noqa: F401
        except ImportError:
            pass

    if not VISUALIZE_DIR.exists():
        print(f"[visualize_screen] 디렉토리를 찾을 수 없습니다: {VISUALIZE_DIR}")
        return

    # 부모 run.py 가 sys.modules['run'] 에 이미 캐시되어 있을 수 있으므로
    # 파일 경로 기반으로 명시적으로 로드한다.
    sys.path.insert(0, str(VISUALIZE_DIR))   # 내부 의존(theme, ui, app 등) 해석용
    os.chdir(VISUALIZE_DIR)                   # config.json / models/ 상대 경로

    # 디스플레이 지정 — 환경변수에서 읽음 (부모가 설정해 둠)
    # ready_event / reveal_event 로 로딩 화면 동기화 (Main UI 와 동시 표시)
    # single_mode / to_vs_queue 로 싱글모니터 토글(숨김/표시) 제어
    target_display = int(os.environ.get("JARVIS_VS_DISPLAY", "0"))
    _patch_qt_target_screen(
        target_display,
        ready_event=ready_event,
        reveal_event=reveal_event,
        single_mode=single_mode,
        to_vs_queue=to_vs_queue,
    )

    vs_run_path = VISUALIZE_DIR / "run.py"
    try:
        spec = importlib.util.spec_from_file_location(
            "visualize_screen_run", vs_run_path
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"spec 로드 실패: {vs_run_path}")
        vs_module = importlib.util.module_from_spec(spec)
        sys.modules["visualize_screen_run"] = vs_module
        spec.loader.exec_module(vs_module)
    except Exception as e:
        print(f"[visualize_screen] import 실패: {e}")
        traceback.print_exc()
        return

    try:
        try:
            # 싱글모니터: from_vs_queue 로 "채팅으로 전환" 신호를 부모에 전달.
            vs_module.main(
                ipc_queue,
                shutdown_event=shutdown_event,
                single_mode=single_mode,
                from_vs_queue=from_vs_queue,
            )
        except TypeError:
            # 구버전 visualize_screen (single_mode/from_vs_queue 미지원) 폴백.
            if single_mode:
                log.warning("visualize_screen 이 토글 인자를 지원하지 않습니다 — "
                            "대시보드에 '채팅으로' 버튼이 없을 수 있음")
            vs_module.main(ipc_queue, shutdown_event=shutdown_event)
    except Exception as e:
        print(f"[visualize_screen] 실행 중 오류: {e}")
        traceback.print_exc()


def _start_visualize_screen(shutdown_event=None, ready_event=None, reveal_event=None,
                            single_mode=False, to_vs_queue=None,
                            from_vs_queue=None) -> tuple[mp.Process | None, "mp.Queue | None"]:
    """visualize_screen 서브프로세스 + IPC 큐 생성.

    실패해도 메인 JARVIS 는 계속 진행되도록 예외를 흡수한다.
    shutdown_event 는 자식의 EXIT 버튼이 부모를 깨우는 데 사용.
    ready_event / reveal_event 는 로딩 화면 동기화용 (Main UI 와 동시 표시).
    single_mode / to_vs_queue / from_vs_queue 는 싱글모니터 토글 제어용.
    """
    if not VISUALIZE_DIR.exists():
        log.warning("visualize_screen 디렉토리가 없어 보조 UI 를 건너뜁니다.")
        return None, None

    try:
        ipc_queue = mp.Queue()
        proc = mp.Process(
            target=_run_visualize_screen,
            args=(ipc_queue, shutdown_event, ready_event, reveal_event,
                  single_mode, to_vs_queue, from_vs_queue),
            name="visualize_screen",
            daemon=False,
        )
        proc.start()
        log.info("visualize_screen 서브프로세스 시작 (pid=%s)", proc.pid)
        return proc, ipc_queue
    except Exception as e:
        log.error("visualize_screen 기동 실패: %s", e)
        return None, None


def _stop_visualize_screen(proc: "mp.Process | None") -> None:
    if proc is None:
        return
    try:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=3)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=2)
    except Exception as e:
        log.debug("visualize_screen 종료 중 오류: %s", e)


# ── BDI_edu (uvicorn) ────────────────────────────────────────────────────────


def _pid_on_port(host: str, port: int) -> "int | None":
    """host:port 를 LISTENING 중인 프로세스의 PID (없으면 None).

    psutil 이 있으면 그것을, 없으면 Windows netstat 출력을 파싱한다.
    """
    try:
        import psutil  # 선택적 의존성
        for c in psutil.net_connections(kind="inet"):
            laddr = c.laddr
            if (c.status == psutil.CONN_LISTEN and laddr and laddr.port == port
                    and laddr.ip in (host, "127.0.0.1", "0.0.0.0", "::")):
                return c.pid
        return None
    except Exception:
        pass

    if os.name == "nt":
        try:
            out = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True, text=True, timeout=5,
            ).stdout
            for line in out.splitlines():
                parts = line.split()
                if (len(parts) >= 5 and parts[0] == "TCP"
                        and parts[3].upper() == "LISTENING"
                        and parts[1].rsplit(":", 1)[-1] == str(port)):
                    return int(parts[4])
        except Exception:
            pass
    return None


def _free_bdi_edu_port() -> None:
    """기동 전, 이전 실행에서 죽지 않은 BDI_edu(uvicorn) 가 포트를 점유 중이면 정리한다.

    이 orphan 은 포트와 logs/bdi.log 를 잡고 있어 새 인스턴스의 바인딩 실패 + 로그
    롤오버 실패(WinError 32) 도배를 유발한다. 단, 포트를 쓰는 게 우리 uvicorn 이 아닌
    (파이썬이 아닌) 프로세스로 확인되면 건드리지 않고 경고만 남긴다.
    """
    pid = _pid_on_port(BDI_EDU_HOST, BDI_EDU_PORT)
    if pid is None or pid == os.getpid():
        return

    name, cmdline = "", ""
    try:
        import psutil
        p = psutil.Process(pid)
        name = p.name() or ""
        cmdline = " ".join(p.cmdline())
    except Exception:
        pass

    looks_like_ours = ("python" in name.lower()) or ("chat_ui" in cmdline) or ("uvicorn" in cmdline)
    if name and not looks_like_ours:
        log.warning("포트 %s 를 다른 프로세스가 점유 중 (pid=%s, %s) — 자동 정리 안 함; "
                    "BDI_edu 기동이 실패할 수 있음", BDI_EDU_PORT, pid, name)
        return

    log.info("이전 BDI_edu 잔여 프로세스 정리 (pid=%s, name=%s, port=%s)",
             pid, name or "?", BDI_EDU_PORT)
    try:
        import psutil
        p = psutil.Process(pid)
        p.terminate()
        try:
            p.wait(timeout=3)
        except Exception:
            p.kill()
    except Exception:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                               capture_output=True, timeout=5)
            else:
                os.kill(pid, signal.SIGKILL)
        except Exception as e:
            log.warning("잔여 프로세스 정리 실패 (pid=%s): %s", pid, e)
            return

    # 포트가 실제로 풀릴 때까지 잠깐 대기
    for _ in range(15):
        if _pid_on_port(BDI_EDU_HOST, BDI_EDU_PORT) is None:
            return
        time.sleep(0.2)


def _start_bdi_edu() -> "subprocess.Popen | None":
    """BDI_edu uvicorn 서버를 별도 프로세스로 기동.

    EDU Chat iframe (http://127.0.0.1:8000/chat) 의 백엔드.
    실패해도 메인 JARVIS 는 계속 진행 (Main Chat 만 동작).
    """
    if not BDI_EDU_DIR.exists():
        log.warning("BDI_edu 디렉토리 없음 — EDU Chat 비활성")
        return None

    # 이전 실행의 잔여 인스턴스가 포트를 점유 중이면 정리 (orphan 재발 방지)
    _free_bdi_edu_port()

    env = os.environ.copy()
    env["PYTHONPATH"] = str(BDI_EDU_DIR) + os.pathsep + env.get("PYTHONPATH", "")

    creation_flags = 0
    if os.name == "nt":
        # Windows: 자식 프로세스를 별도 그룹으로 → 부모 콘솔 Ctrl+C 이벤트로부터 격리
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "uvicorn",
                "interface.chat_ui:app",
                "--host", BDI_EDU_HOST,
                "--port", str(BDI_EDU_PORT),
            ],
            cwd=str(BDI_EDU_DIR),
            env=env,
            creationflags=creation_flags,
        )
        # 포트 충돌 / import 에러로 즉시 종료되는지 백그라운드에서 감시 — 메인 시작을 막지 않음
        def _watchdog(p: "subprocess.Popen") -> None:
            time.sleep(1.5)
            if p.poll() is not None:
                log.error("BDI_edu 즉시 종료됨 (exit=%s, %s:%s) — EDU Chat 비활성",
                          p.returncode, BDI_EDU_HOST, BDI_EDU_PORT)
        threading.Thread(
            target=_watchdog,
            args=(proc,),
            name="bdi-edu-watchdog",
            daemon=True,
        ).start()
        log.info("BDI_edu uvicorn 시작 (pid=%s, %s:%s)",
                 proc.pid, BDI_EDU_HOST, BDI_EDU_PORT)
        return proc
    except Exception as e:
        log.error("BDI_edu 기동 실패: %s", e)
        return None


def _stop_bdi_edu(proc: "subprocess.Popen | None") -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        # Windows: CREATE_NEW_PROCESS_GROUP 으로 띄웠으므로 CTRL_BREAK_EVENT 로
        # uvicorn lifespan shutdown 콜백을 정상 호출. 비-Windows 는 SIGTERM.
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning("BDI_edu graceful shutdown 타임아웃 — terminate")
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
    except Exception as e:
        log.debug("BDI_edu 종료 중 오류: %s", e)


def _find_electron() -> str:
    """electron 실행 파일 경로 (electron_poc 로컬 node_modules)."""
    name = "electron.cmd" if os.name == "nt" else "electron"
    return str(ELECTRON_DIR / "node_modules" / ".bin" / name)


def main() -> None:
    """메인 진입점 — Electron 메인 UI + 보조 컴포넌트(visualize_screen, BDI_edu) 기동."""
    # 로깅을 최우선 초기화 — 이후 서브프로세스 기동 로그가 jarvis.log 에 기록되도록.
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            handlers=[
                logging.FileHandler('jarvis.log', encoding='utf-8'),
                logging.StreamHandler(),
            ],
        )
    log.info("Display 할당 — main=%d, visualize=%d", MAIN_UI_DISPLAY, VISUALIZE_DISPLAY)

    electron_bin = _find_electron()
    if not Path(electron_bin).exists():
        log.error("Electron 미설치 — electron_poc 에서 `npm install` 필요: %s", electron_bin)
        print("Electron 이 설치되지 않았습니다. electron_poc 에서 `npm install` 후 다시 실행하세요.")
        return

    # ── 보조 컴포넌트 (best-effort) ──
    bdi_proc = None
    vs_proc = None
    try:
        bdi_proc = _start_bdi_edu()
    except Exception as e:
        log.warning("BDI_edu 기동 실패: %s", e)
    try:
        # Electron 모드: 로딩 reveal 코디네이션/싱글모드 토글 없이 지정 모니터에 즉시 표시.
        vs_proc, _vs_queue = _start_visualize_screen()
    except Exception as e:
        log.warning("visualize_screen 기동 실패: %s", e)

    # ── Electron 메인 UI (JARVIS WS 백엔드는 electron_poc/main.js 가 spawn) ──
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)   # Electron 이 Node 로 실행되지 않도록 필수
    log.info("Electron 기동: %s (cwd=%s)", electron_bin, ELECTRON_DIR)

    electron = None
    try:
        electron = subprocess.Popen([electron_bin, "."], cwd=str(ELECTRON_DIR), env=env)
        electron.wait()   # 창이 닫힐 때까지(또는 EXIT) 블로킹
    except KeyboardInterrupt:
        print("\nJARVIS(Electron) 중단됨.")
    except Exception as e:
        print(f"\n오류 발생: {e}")
        print("자세한 내용은 jarvis.log 파일을 확인하세요.")
        traceback.print_exc()
    finally:
        try:
            if electron is not None and electron.poll() is None:
                electron.terminate()
        except Exception:
            pass
        _stop_visualize_screen(vs_proc)
        _stop_bdi_edu(bdi_proc)


if __name__ == "__main__":
    mp.freeze_support()  # PyInstaller .exe 빌드 호환
    main()