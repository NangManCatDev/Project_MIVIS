"""
JARVIS Electron 런처 (run.py 의 Electron 판).

기동 구성:
  1. Electron 메인 UI (electron_poc) — 풀스크린. 자체적으로 JARVIS WS 백엔드(JarvisApp,
     ws_gui, :8137)를 spawn 한다(electron_poc/main.js). → 채팅/LLM/음성 + 인앱 브라우저
     (<webview>) + 파일탐색 + 콘솔.
  2. BDI_edu (uvicorn, :8000) — EDU Chat iframe 백엔드.
  3. visualize_screen (PyQt) — Second UI 대시보드 (best-effort).

run.py 의 보조 컴포넌트 런처(_start_bdi_edu / _start_visualize_screen / _stop_*)를 재사용한다.
Electron 창이 닫히면(또는 EXIT) 전체를 정리한다.

실행:  python run_electron.py
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ELECTRON_DIR = ROOT / "electron_poc"

# run.py 모듈 재사용 (디스플레이 감지 + 보조 컴포넌트 런처). 모듈 로드 시 main.app 도 import.
import run as jr  # noqa: E402

log = logging.getLogger(__name__)


def _find_electron() -> str:
    """electron 실행 파일 경로 (로컬 node_modules)."""
    name = "electron.cmd" if os.name == "nt" else "electron"
    exe = ELECTRON_DIR / "node_modules" / ".bin" / name
    return str(exe)


def main() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            handlers=[logging.FileHandler("jarvis.log", encoding="utf-8"),
                      logging.StreamHandler()],
        )

    electron_bin = _find_electron()
    if not Path(electron_bin).exists():
        log.error("Electron 미설치 — electron_poc 에서 `npm install` 필요: %s", electron_bin)
        return

    # ── 보조 컴포넌트 (best-effort) ──
    bdi_proc = None
    vs_proc = None
    try:
        bdi_proc = jr._start_bdi_edu()
    except Exception as e:
        log.warning("BDI_edu 기동 실패: %s", e)
    try:
        # Electron 모드: 로딩 reveal 코디네이션 없이 즉시 표시(ready/reveal 미전달).
        vs_proc, _vs_queue = jr._start_visualize_screen()
    except Exception as e:
        log.warning("visualize_screen 기동 실패: %s", e)

    # ── Electron 메인 UI (백엔드는 main.js 가 spawn) ──
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)   # Electron 이 Node 로 실행되지 않도록 필수
    log.info("Electron 기동: %s (cwd=%s)", electron_bin, ELECTRON_DIR)
    electron = subprocess.Popen([electron_bin, "."], cwd=str(ELECTRON_DIR), env=env)

    try:
        electron.wait()   # 창이 닫힐 때까지(또는 EXIT) 블로킹
    except KeyboardInterrupt:
        print("\nJARVIS(Electron) 중단됨.")
    finally:
        try:
            if electron.poll() is None:
                electron.terminate()
        except Exception:
            pass
        try:
            jr._stop_visualize_screen(vs_proc)
        except Exception:
            pass
        try:
            jr._stop_bdi_edu(bdi_proc)
        except Exception:
            pass


if __name__ == "__main__":
    import multiprocessing as mp
    mp.freeze_support()
    main()
