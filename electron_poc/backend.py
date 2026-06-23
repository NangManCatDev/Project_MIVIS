"""[phase 5b] JARVIS Python 백엔드 런처 (Electron/WebSocket GUI).

JARVIS_GUI=ws 로 JarvisApp 을 띄우면:
  initialize_gui() → JarvisWsGUI (FastAPI WS /ws 준비)
  initialize_services() → 음성/캘린더/LLM 등 (백그라운드 스레드)
  gui.run() → uvicorn WS 서버(블로킹). Electron 렌더러가 ws://127.0.0.1:8137/ws 로 연결.

채팅(on_send_message)은 실제 LLM 스트리밍이 WS 로 흘러가 Electron 채팅에 표시된다.
(파일탐색/콘솔/지도 client_id 는 Electron 메인(Node)이 처리 — 백엔드와 무관)
"""
import os
import sys
from pathlib import Path

# stdout/stderr 를 UTF-8 로 — 한국어 Windows 기본(cp949)에선 GPT-SoVITS 등이 출력하는
# 중국어 문자(예: 处)가 cp949 인코딩 불가라 UnicodeEncodeError 가 나고, 그게 TTS
# fragment 생성을 중단시킨다(=GPT-SoVITS 무음). UTF-8 로 모든 유니코드를 안전하게 출력.
for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ROOT: config.json·상대경로의 기준 + main 패키지를 import 할 위치.
#  - frozen(PyInstaller exe): exe 가 있는 폴더(backend exe·config.json 동거, main 번들됨).
#  - 스크립트: backend.py 옆에 main/ 이 있으면(=TTS 팩 JavisTTS/) 거기가 ROOT,
#    없으면 부모(=개발 electron_poc/ 의 부모 프로젝트 루트)가 ROOT. 둘 다 sys.path 에 추가.
#    (이 분기로 'electron_poc/backend.py'(개발)와 'JavisTTS/backend.py'(팩)가 한 코드로 동작.)
if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    _here = Path(__file__).resolve().parent
    ROOT = _here if (_here / "main").is_dir() else _here.parent
    sys.path.insert(0, str(ROOT))
os.chdir(ROOT)                      # config.json / 상대 경로 기준
os.environ["JARVIS_GUI"] = "ws"     # JarvisApp 이 JarvisWsGUI 를 선택

from main.app import JarvisApp


def main():
    app = JarvisApp()               # config.json 로드
    app.start()                     # initialize_gui(ws) + services + gui.run()(uvicorn, blocking)


if __name__ == "__main__":
    main()
