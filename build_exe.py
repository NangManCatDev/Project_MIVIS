"""
MIVIS 백엔드 빌드 스크립트 (Electron 배포용 경량 onedir)
사용법: python build_exe.py

배포 구조(plan): Electron 이 진입점이고 main.js 가 Python 백엔드를 spawn 한다.
이 스크립트는 그 '백엔드'(electron_poc/backend.py → MivisApp, MIVIS_GUI=ws)만
PyInstaller --onedir 로 빌드한다. electron-builder 가 dist/MivisBackend/ 를
extraResources 로 동봉해 배포 폴더(Mivis/)에 넣는다.

설계 메모:
  · 진입점은 run.py(개발용 Electron 런처)가 아니라 backend.py(WS 백엔드).
    run.py 가 띄우던 BDI_edu 는 backend.py 경로에 없어 배포에서 자동 제외된다
    (정책: 배포 시 비활성).
  · TTS 엔진은 동봉하지 않는다 — 합성은 전부 외부 엔진 서버가 HTTP 로 한다
    (현재 Style-Bert-VITS2, config.json 의 tts.api_server_cmd 가 가리키는 곳).
    voice.py 는 torch 도 엔진 라이브러리도 import 하지 않으므로 --exclude-module 해도 안전하다.
    **엔진이 안 떠 있으면 음성이 나가지 않는다**(화면 답변은 정상). 예전엔 pyttsx3 로 폴백했지만
    기계음이 캐릭터 목소리를 대신하는 데다 고품질 음성 미기동을 가려 버려서 제거했다.
  · 결과 백엔드는 수백MB 수준(torch 없음).
"""
import PyInstaller.__main__
import sys
import json
import importlib.util
from pathlib import Path

# 한국어 Windows 기본 stdout(cp949)에선 안내 문구의 em-dash(—)/화살표 등이 인코딩 불가라
# 빌드는 성공해도 마지막 print 에서 UnicodeEncodeError(exit 1)가 났다. UTF-8 로 재설정.
for _s in ("stdout", "stderr"):
    try:
        getattr(sys, _s).reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def check_pathlib_conflict():
    """pathlib backport 패키지 충돌 확인"""
    try:
        spec = importlib.util.find_spec('pathlib')
        if spec is None or spec.origin is None:
            return True
        pathlib_path = Path(spec.origin)
        if 'site-packages' in str(pathlib_path) or 'dist-packages' in str(pathlib_path):
            print("경고: 오래된 pathlib backport 패키지가 설치되어 있습니다.")
            print(f"위치: {pathlib_path}")
            print("다음 명령어로 제거하세요:")
            print("  python.exe -m pip uninstall pathlib -y")
            return False
    except Exception:
        pass
    return True


def _add_data(src: str, dst: str) -> str:
    """플랫폼에 맞는 --add-data 옵션 문자열 생성 (src 존재 시에만 호출)."""
    sep = ";" if sys.platform == "win32" else ":"
    return f"--add-data={src}{sep}{dst}"


# 빌드에 동봉할 config 에서 반드시 비워야 하는 자리 — (최상위, 하위) 경로.
# 값이 **비밀**인 것만 넣는다. calendar 의 credentials_file/token_file 은 파일 '이름'
# 이라 비밀이 아니다(실제 비밀은 %APPDATA%/MIVIS 에 있고 동봉되지 않는다).
_SECRET_KEYS = [
    ("llm", "api_key"),
    ("kakao", "rest_api_key"),
    ("mobile", "token"),
]


def _sanitized_config(root: Path, out_dir: Path) -> "Path | None":
    """개발자 config.json 에서 비밀만 비운 사본을 만들어 그 경로를 돌려준다.

    ⚠ 이게 없으면 **개발자의 살아 있는 API 키가 배포본에 그대로 실린다.**
    실제로 그랬다 — 2026-06-23 빌드가 만든 Javis-v1.0.0-win-x64.zip 안
    resources/backend/JarvisBackend/_internal/config.json 에 그때 쓰던 OpenAI 키·
    카카오 REST 키·폰 페어링 토큰이 평문으로 들어 있었다. zip 은 남에게 건네라고
    만드는 물건이라 그대로 두면 그게 곧 유출이다.

    비우기만 하고 키 자체는 지우지 않는다 — 앱이 키의 **존재**를 보고 UI 를 그리는
    자리가 있어서, 키를 통째로 없애면 설정 화면이 달라진다. 빈 문자열이면
    "아직 안 넣었다" 와 같은 상태가 된다.
    """
    src = root / "config.json"
    if not src.exists():
        return None
    try:
        cfg = json.loads(src.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"⚠ config.json 을 읽지 못했습니다({e}) — 동봉하지 않습니다.")
        return None

    wiped = []
    for top, key in _SECRET_KEYS:
        sec = cfg.get(top)
        if isinstance(sec, dict) and sec.get(key):
            sec[key] = ""
            wiped.append(f"{top}.{key}")

    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / "config.json"
    dst.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
    print("  config.json 동봉 — 비운 비밀: " + (", ".join(wiped) if wiped else "(없음)"))
    return dst


# TTS/ML 무거운 의존성 — 배포에서 제외. voice.py 는 엔진 라이브러리를 import 하지 않으므로
# (합성은 전부 외부 서버 HTTP) 빼도 채팅·BDI 등 핵심 동작엔 영향 없다.
_EXCLUDE_TTS = [
    "torch", "torchaudio", "torchvision",
    "librosa", "numba", "llvmlite",
    "transformers", "onnxruntime",
    "matplotlib", "tensorboard", "scipy",
]
# 폐기된 Qt 잔재 — .venv 에 남아 PyInstaller 가 끌어들이면 수백MB 낭비.
_EXCLUDE_QT = ["PyQt5", "PyQt6", "PySide2", "PySide6"]


def build_backend(exe_name: str = "MivisBackend", console_mode: bool = True):
    """MIVIS Python 백엔드(backend.py)를 onedir 로 빌드.

    Args:
        exe_name: 생성될 실행 파일/폴더 이름
        console_mode: True면 콘솔(로그 확인), False면 GUI 모드
    """
    if not check_pathlib_conflict():
        print("\n빌드를 중단합니다.")
        sys.exit(1)

    root = Path(__file__).parent
    # 진입점: Electron 이 spawn 하는 WS 백엔드.
    script_path = root / "electron_poc" / "backend.py"
    if not script_path.exists():
        print(f"오류: {script_path} 를 찾을 수 없습니다.")
        sys.exit(1)

    # --- 데이터 파일(코드 자원만 — TTS 모델·엔진은 동봉 안 함) ---
    data_options = []
    _clean_cfg = _sanitized_config(root, root / "build" / "_sanitized")
    if _clean_cfg is not None:
        data_options.append(_add_data(str(_clean_cfg), "."))
    if (root / "main" / "static").exists():
        # 백엔드는 정적파일을 직접 서빙하진 않지만(Electron 이 로드), 일부 경로 참조 대비 동봉.
        data_options.append(_add_data("main/static", "main/static"))
    if (root / "system_prompt").exists():
        data_options.append(_add_data("system_prompt", "system_prompt"))

    # --- PyInstaller 옵션 ---
    options = [
        str(script_path),
        f"--name={exe_name}",
        "--onedir",
        "--clean",
        "--noconfirm",
    ] + data_options

    # 백엔드(MivisApp, ws) 관련 import
    options.extend([
        "--hidden-import=main",
        "--hidden-import=main.app",
        "--hidden-import=main.gui.ws_gui",
        "--hidden-import=main.gui.webview_gui",
        "--hidden-import=main.speech.voice",
        "--hidden-import=main.speech.voice_agent",
        "--hidden-import=main.llm.llm_client",
        "--hidden-import=main.llm.prompt_manager",
        "--hidden-import=main.llm.agent_tools",
        "--hidden-import=main.llm.agent_rag",
        "--hidden-import=main.integrations.calendar_service",
        "--hidden-import=main.integrations.calendar_client",
        "--hidden-import=main.integrations.location_service",
        # 길찾기: 카카오 단독(2026-08-07 네이버·ODsay 제거).
        "--hidden-import=main.integrations.kakao_map_client",
        "--hidden-import=main.integrations.kakao_transit_client",
        "--hidden-import=main.integrations.transport_service",
        "--hidden-import=main.integrations.transport_dto",
        "--hidden-import=main.conversation.conversation_state_tracker",
        "--hidden-import=main.conversation.utterance_decision_engine",
        "--hidden-import=main.conversation.utterance_helpers",
        "--hidden-import=main.conversation.event_based_trigger",
        "--hidden-import=main.conversation.followup_analyzer",
        "--hidden-import=main.conversation.user_mode",
        "--hidden-import=main.features.character_manager",
        # PDF 학습 도구. 엔진은 함수 안에서 늦게 import 되므로(PDF 를 안 열면 로드조차
        # 안 한다) 여기 이름을 적지 않으면 정적 분석이 놓칠 수 있다.
        "--hidden-import=main.features.pdf_study",
        # PyMuPDF 는 순수 파이썬이 아니라 mupdf 네이티브 바이너리를 함께 들고 다닌다 —
        # hidden-import 만으로는 .pyd/.dll 이 안 따라와서 collect-all 이 필요하다.
        "--collect-all=pymupdf",
        "--hidden-import=fitz",
        "--hidden-import=pypdf",
        # STT — 가벼움, 유지. (TTS 는 외부 엔진 서버가 HTTP 로 하므로 동봉할 것이 없다.)
        "--hidden-import=speech_recognition",
        # LLM
        "--hidden-import=openai",
        "--hidden-import=anthropic",
        "--hidden-import=tiktoken",
        "--hidden-import=tiktoken_ext",
        "--hidden-import=tiktoken_ext.openai_public",
        # WS 백엔드(FastAPI/uvicorn/websockets)
        "--hidden-import=fastapi",
        "--hidden-import=uvicorn",
        "--hidden-import=websockets",
        "--collect-submodules=uvicorn",
    ])

    # TTS/ML·Qt 제외 — 배포 경량화
    for mod in _EXCLUDE_TTS + _EXCLUDE_QT:
        options.append(f"--exclude-module={mod}")

    options.append("--console" if console_mode else "--windowed")
    print("빌드 모드:", "콘솔" if console_mode else "GUI")

    print("=" * 50)
    print(f"{exe_name} (경량 백엔드, TTS 제외) onedir 빌드 시작")
    print("진입점:", script_path)
    print("=" * 50)

    try:
        PyInstaller.__main__.run(options)
        # 살균한 config 는 --add-data '.' 로 넣어도 PyInstaller 6 onedir 에선 _internal/ 에 들어간다. 백엔드와
        # main.js 는 exe 폴더의 config.json 을 읽으므로 동봉한 값(tts.api_url 등)이 한 번도 안 읽혔다(감사) — 옆에 둔다.
        if _clean_cfg is not None:
            import shutil
            exe_dir = root / "dist" / exe_name
            if exe_dir.is_dir():
                shutil.copy2(str(_clean_cfg), str(exe_dir / "config.json"))
                print(f"  config.json → dist/{exe_name}/ (exe 옆)")
        print("\n빌드 완료!")
        print(f"dist/{exe_name}/ — electron-builder 가 backend/ 로 동봉합니다.")
        _print_guide()
    except Exception as e:
        print(f"\n빌드 실패: {e}")
        sys.exit(1)


def _print_guide():
    print("\n" + "=" * 50)
    print("다음 단계(Electron 패키징):")
    print("  cd electron_poc")
    print("  npm install            # 최초 1회 (electron-builder 포함)")
    print("  npm run dist           # Mivis 배포 폴더 생성(backend 동봉)")
    print("")
    print("TTS 엔진은 이 백엔드에 포함되지 않습니다.")
    print("음성은 외부 엔진 서버(Style-Bert-VITS2) 담당 — 안 떠 있으면 무음.")
    print("=" * 50)


def build_main():
    build_backend("MivisBackend", console_mode=True)


if __name__ == "__main__":
    build_main()
