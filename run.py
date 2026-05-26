"""
JARVIS 메인 프로그램
LLM 기반 대화형 음성 인터페이스

run.py 는 다음 컴포넌트를 동시에 기동한다:
  1. JARVIS 메인 (pywebview) — Main Chat / EDU Chat 두 모드
  2. visualize_screen (PyQt5) — 보조 IoT 대시보드 (multiprocessing 서브프로세스)
  3. BDI_edu (uvicorn) — EDU Chat iframe 의 백엔드 (subprocess.Popen, port 8000)

각 보조 컴포넌트는 자체 이벤트 루프를 가지므로 격리된 프로세스로 띄운다.
이벤트 IPC(emotion / device 동기화) 배선은 후속 작업이며 현재는 시작/종료만 연결.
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

from main.app import JarvisApp


log = logging.getLogger(__name__)

ROOT          = Path(__file__).resolve().parent
VISUALIZE_DIR = ROOT / "visualize_screen"
BDI_EDU_DIR   = ROOT / "BDI_edu"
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


def _patch_qt_target_screen(target_idx: int) -> None:
    """QMainWindow.showFullScreen 를 monkey-patch 해서 지정된 스크린에 띄운다.

    visualize_screen/run.py 는 `window.showFullScreen()` 으로 fullscreen 을 호출하는데
    Qt 는 기본적으로 primary 스크린을 사용한다. 호출 직전에 windowHandle()/move() 로
    target screen 을 지정해주면 그 모니터에서 fullscreen 으로 표시된다.

    target_idx 가 범위를 벗어나면 0 (primary) 로 폴백.
    """
    try:
        from PyQt5.QtWidgets import QApplication, QMainWindow
    except Exception:
        return  # PyQt5 가 없으면 그냥 패스

    _orig_show_fullscreen = QMainWindow.showFullScreen

    def _show_on_target(self):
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
        return _orig_show_fullscreen(self)

    QMainWindow.showFullScreen = _show_on_target


def _run_visualize_screen(ipc_queue, shutdown_event=None) -> None:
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
    target_display = int(os.environ.get("JARVIS_VS_DISPLAY", "0"))
    _patch_qt_target_screen(target_display)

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
        vs_module.main(ipc_queue, shutdown_event=shutdown_event)
    except Exception as e:
        print(f"[visualize_screen] 실행 중 오류: {e}")
        traceback.print_exc()


def _start_visualize_screen(shutdown_event=None) -> tuple[mp.Process | None, "mp.Queue | None"]:
    """visualize_screen 서브프로세스 + IPC 큐 생성.

    실패해도 메인 JARVIS 는 계속 진행되도록 예외를 흡수한다.
    shutdown_event 는 자식의 EXIT 버튼이 부모를 깨우는 데 사용.
    """
    if not VISUALIZE_DIR.exists():
        log.warning("visualize_screen 디렉토리가 없어 보조 UI 를 건너뜁니다.")
        return None, None

    try:
        ipc_queue = mp.Queue()
        proc = mp.Process(
            target=_run_visualize_screen,
            args=(ipc_queue, shutdown_event),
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


def _start_bdi_edu() -> "subprocess.Popen | None":
    """BDI_edu uvicorn 서버를 별도 프로세스로 기동.

    EDU Chat iframe (http://127.0.0.1:8000/chat) 의 백엔드.
    실패해도 메인 JARVIS 는 계속 진행 (Main Chat 만 동작).
    """
    if not BDI_EDU_DIR.exists():
        log.warning("BDI_edu 디렉토리 없음 — EDU Chat 비활성")
        return None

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


def main() -> None:
    """메인 프로그램 진입점"""
    # 로깅을 최우선 초기화 — 이후 서브프로세스 기동 로그가 jarvis.log 에 기록되도록.
    # JarvisApp 생성자에도 동일 가드가 있어 중복 호출은 안전.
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

    app: JarvisApp | None = None
    # 자식(visualize_screen) 의 EXIT 버튼 → 부모(메인 webview) 종료 신호 전달용.
    # 자식이 set() 하면 아래 watcher 스레드가 app.gui.close() 를 호출한다.
    shutdown_event = mp.Event()
    vs_proc, vs_queue = _start_visualize_screen(shutdown_event=shutdown_event)
    bdi_proc = _start_bdi_edu()

    try:
        app = JarvisApp(ipc_queue=vs_queue)

        # visualize_screen 의 EXIT 버튼 감시 — 이벤트 발생 시 webview 를 닫아
        # app.start() 의 webview.start() 블로킹에서 빠져나가게 한다. 그러면
        # 이 함수의 finally 블록이 두 서브프로세스를 정리한다.
        def _vs_exit_watcher() -> None:
            shutdown_event.wait()
            log.info("visualize_screen 에서 종료 요청 수신 — JARVIS 전체 종료")
            try:
                if app and app.gui:
                    app.gui.close()
            except Exception as e:
                log.error("종료 watcher 처리 중 오류: %s", e)
        threading.Thread(
            target=_vs_exit_watcher,
            name="vs-exit-watcher",
            daemon=True,
        ).start()

        app.start()
    except KeyboardInterrupt:
        print("\nJARVIS가 사용자에 의해 중단되었습니다.")
    except Exception as e:
        print(f"\n오류 발생: {e}")
        print("자세한 내용은 jarvis.log 파일을 확인하세요.")
        traceback.print_exc()
        try:
            input("\n계속하려면 Enter를 누르세요...")
        except (KeyboardInterrupt, EOFError):
            pass
    finally:
        if app:
            try:
                app.shutdown()
            except Exception:
                pass
        _stop_visualize_screen(vs_proc)
        _stop_bdi_edu(bdi_proc)


if __name__ == "__main__":
    mp.freeze_support()  # PyInstaller .exe 빌드 호환
    main()