"""
JARVIS 메인 프로그램
LLM 기반 대화형 음성 인터페이스

run.py 는 두 개의 UI 를 동시에 기동한다:
  1. JARVIS 메인 (pywebview) — 대화 / 음성
  2. visualize_screen (PyQt5) — 보조 IoT 대시보드 (별도 서브프로세스)

두 GUI 가 각자 자체 이벤트 루프를 가지므로 visualize_screen 은
multiprocessing 으로 격리해서 띄운다. 이벤트 IPC(emotion / device 동기화)
배선은 후속 작업이며 현재는 시작/종료만 연결한다.
"""
from __future__ import annotations

import importlib.util
import logging
import multiprocessing as mp
import os
import sys
import traceback
from pathlib import Path

from main.app import JarvisApp


log = logging.getLogger(__name__)

VISUALIZE_DIR = Path(__file__).resolve().parent / "visualize_screen"


def _run_visualize_screen(ipc_queue) -> None:
    """visualize_screen 서브프로세스 진입점.

    Windows multiprocessing 의 spawn 방식은 자식이 메인 모듈을
    재임포트하므로 이 함수는 모듈 최상위에 있어야 한다.
    """
    if not VISUALIZE_DIR.exists():
        print(f"[visualize_screen] 디렉토리를 찾을 수 없습니다: {VISUALIZE_DIR}")
        return

    # 부모 run.py 가 sys.modules['run'] 에 이미 캐시되어 있을 수 있으므로
    # 파일 경로 기반으로 명시적으로 로드한다.
    sys.path.insert(0, str(VISUALIZE_DIR))   # 내부 의존(theme, ui, app 등) 해석용
    os.chdir(VISUALIZE_DIR)                   # config.json / models/ 상대 경로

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
        vs_module.main(ipc_queue)
    except Exception as e:
        print(f"[visualize_screen] 실행 중 오류: {e}")
        traceback.print_exc()


def _start_visualize_screen() -> tuple[mp.Process | None, "mp.Queue | None"]:
    """visualize_screen 서브프로세스 + IPC 큐 생성.

    실패해도 메인 JARVIS 는 계속 진행되도록 예외를 흡수한다.
    """
    if not VISUALIZE_DIR.exists():
        log.warning("visualize_screen 디렉토리가 없어 보조 UI 를 건너뜁니다.")
        return None, None

    try:
        ipc_queue = mp.Queue()
        proc = mp.Process(
            target=_run_visualize_screen,
            args=(ipc_queue,),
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


def main() -> None:
    """메인 프로그램 진입점"""
    app: JarvisApp | None = None
    vs_proc, _vs_queue = _start_visualize_screen()

    try:
        app = JarvisApp()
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


if __name__ == "__main__":
    mp.freeze_support()  # PyInstaller .exe 빌드 호환
    main()
