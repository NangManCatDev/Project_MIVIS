"""
.exe 빌드 스크립트 (onedir 배포)
사용법: python build_exe.py

배포 형태: PyInstaller --onedir.
  dist/Javis/
    ├─ Javis.exe              ← 실행 파일
    ├─ _internal/             ← 파이썬 런타임 + torch+CUDA + 의존 라이브러리
    ├─ GPT-SoVITS/            ← TTS 추론 코드·사전학습 모델·v2Pro 가중치 (동봉)
    ├─ TTS_Models/            ← 캐릭터별 음성 모델 (동봉)
    ├─ main/static/, system_prompt/ ...
배포 시 dist/Javis/ 폴더를 통째로 zip 해서 전달 → 사용자는 추가 설치 없이 Javis.exe 실행.

설계 메모:
  · GPT-SoVITS 는 PyInstaller 가 코드로 분석하기 까다로워(chdir·동적 import·상대경로),
    '데이터'로 동봉한다(--add-data). voice.py 의 _app_root() 가 frozen 시 exe 폴더를 기준으로
    잡고, _initialize_gpt_sovits 가 런타임에 sys.path 에 추가해 사용한다.
  · GPT-SoVITS 폴더는 venv311(7.5G)·logs(7.8G)·token.json·jarvis_state.db 등 거대/민감
    항목이 섞여 있어 통째 복사 금지. 추론에 필요한 하위만 화이트리스트로 동봉한다.
  · torch+CUDA 는 exe 에 번들(사용자 추가 설치 불필요). PyQt5 는 폐기된 잔재라 제외.
"""
import PyInstaller.__main__
import sys
import importlib.util
from pathlib import Path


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
    """플랫폼에 맞는 --add-data 옵션 문자열 생성 (src 가 실제로 존재할 때만 호출)."""
    sep = ";" if sys.platform == "win32" else ":"
    return f"--add-data={src}{sep}{dst}"


# GPT-SoVITS 에서 추론에 필요한 하위 항목만 화이트리스트로 동봉한다(나머지는 제외).
# (블랙리스트보다 화이트리스트가 안전 — venv311·logs·token.json·db 등 거대/민감 항목 자동 배제.)
#   · GPT_SoVITS/ 코어 코드 + pretrained_models(사전학습) — 통째(코드 트리 동적 import 보존).
#   · GPT_weights_v2Pro / SoVITS_weights_v2Pro — voice.py 가 쓰는 export 가중치(v2Pro 만).
# 주의: GPT_SoVITS/ 통째에는 __pycache__·TEMP 등 잡파일이 섞일 수 있으나 무해(용량만 약간).
#       핵심은 venv311·logs 같은 수GB 항목을 GPT-SoVITS '최상위'에서 안 넣는 것.
_GPT_SOVITS_INCLUDE = [
    "GPT_SoVITS",            # 추론 코드 트리 + pretrained_models (동적 import 보존 위해 통째)
    "GPT_weights_v2Pro",     # GPT export 가중치
    "SoVITS_weights_v2Pro",  # SoVITS export 가중치
    "tools",                 # GPT-SoVITS 내부 모듈(i18n 등)이 tools 를 import 하는 경우 대비
    "configs",               # 일부 추론 설정 참조
]


def _collect_gpt_sovits_data(root: Path) -> list:
    """GPT-SoVITS 추론 필수 하위를 --add-data 옵션으로. 존재하는 것만 추가.
    dst 는 'GPT-SoVITS/<항목>' 으로 둬서 런타임 폴더 구조(exe 옆 GPT-SoVITS/)를 그대로 재현."""
    opts = []
    gs = root / "GPT-SoVITS"
    if not gs.exists():
        print("경고: GPT-SoVITS 폴더가 없습니다 — TTS 없이 빌드됩니다(pyttsx3 폴백).")
        return opts
    for item in _GPT_SOVITS_INCLUDE:
        src = gs / item
        if src.exists():
            opts.append(_add_data(str(src), f"GPT-SoVITS/{item}"))
            print(f"  동봉: GPT-SoVITS/{item}")
        else:
            print(f"  (없음, 건너뜀): GPT-SoVITS/{item}")
    return opts


def build_exe(script_name: str = "run.py", exe_name: str = "Javis", console_mode: bool = True):
    """실행 파일 빌드 (onedir)

    Args:
        script_name: 빌드할 스크립트 파일명
        exe_name: 생성될 실행 파일/폴더 이름
        console_mode: True면 콘솔 창 표시(에러 확인), False면 GUI 모드(콘솔 숨김)
    """
    if not check_pathlib_conflict():
        print("\n빌드를 중단합니다.")
        sys.exit(1)

    root = Path(__file__).parent
    script_path = root / script_name
    if not script_path.exists():
        print(f"오류: {script_name} 파일을 찾을 수 없습니다.")
        sys.exit(1)

    # --- 데이터 파일 목록 ---
    data_options = []

    # config.json - exe 옆에 없으면 번들 기본값 제공
    if (root / "config.json").exists():
        data_options.append(_add_data("config.json", "."))
    # main/static - webview용 HTML/CSS/JS
    if (root / "main" / "static").exists():
        data_options.append(_add_data("main/static", "main/static"))
    # system_prompt - 시스템 프롬프트 txt
    if (root / "system_prompt").exists():
        data_options.append(_add_data("system_prompt", "system_prompt"))

    # TTS_Models - 캐릭터별 음성 모델(동봉). voice.py _app_root() 가 exe 옆에서 찾는다.
    if (root / "TTS_Models").exists():
        data_options.append(_add_data("TTS_Models", "TTS_Models"))
        print("  동봉: TTS_Models")
    else:
        print("  (없음): TTS_Models — 캐릭터 음성 미동봉")

    # GPT-SoVITS - 추론 필수 하위만 화이트리스트로 동봉
    print("GPT-SoVITS 동봉 항목:")
    data_options.extend(_collect_gpt_sovits_data(root))

    # --- PyInstaller 옵션 ---
    options = [
        str(script_path),
        f"--name={exe_name}",
        "--onedir",        # 단일 exe 대신 폴더 배포(GB급 데이터 동봉·빠른 시작)
        "--clean",
        "--noconfirm",
    ] + data_options

    # 메인 애플리케이션 관련 import (run.py 빌드 시에만)
    if script_name == "run.py":
        options.extend([
            "--hidden-import=main",
            "--hidden-import=main.app",
            # GUI 백엔드 (initialize_gui 에서 lazy import)
            "--hidden-import=main.ws_gui",
            "--hidden-import=main.webview_gui",
            "--hidden-import=main.bdi_debug",
            "--hidden-import=main.voice",
            "--hidden-import=main.voice_agent",
            "--hidden-import=main.llm_client",
            "--hidden-import=main.prompt_manager",
            "--hidden-import=main.agent_tools",
            "--hidden-import=main.agent_rag",
            "--hidden-import=main.calendar_service",
            "--hidden-import=main.calendar_client",
            "--hidden-import=main.location_service",
            "--hidden-import=main.naver_api_client",
            "--hidden-import=main.transport_service",
            "--hidden-import=main.transport_dto",
            "--hidden-import=main.conversation_state_tracker",
            "--hidden-import=main.utterance_decision_engine",
            "--hidden-import=main.utterance_helpers",
            "--hidden-import=main.event_based_trigger",
            "--hidden-import=main.followup_analyzer",
            "--hidden-import=main.user_mode",
            "--hidden-import=main.tts_trainer",
            "--hidden-import=main.character_manager",
            # speech / tts
            "--hidden-import=speech_recognition",
            "--hidden-import=pyttsx3",
            "--hidden-import=pyttsx3.drivers",
            "--hidden-import=pyttsx3.drivers.sapi5",
            # GPT-SoVITS TTS — torch+CUDA·오디오 라이브러리(추가 설치 없이 동작하도록 번들)
            "--hidden-import=torch",
            "--hidden-import=torchaudio",
            "--hidden-import=numpy",
            "--hidden-import=librosa",
            "--hidden-import=soundfile",
            "--hidden-import=pygame",
            "--collect-data=librosa",
            # LLM
            "--hidden-import=openai",
            "--hidden-import=anthropic",
            "--hidden-import=tiktoken",
            "--hidden-import=tiktoken_ext",
            "--hidden-import=tiktoken_ext.openai_public",
            # webview (pywebview) + ws(Electron) 백엔드
            "--hidden-import=webview",
            "--hidden-import=webview.platforms.winforms",
            "--collect-data=webview",
            "--hidden-import=fastapi",
            "--hidden-import=uvicorn",
            "--hidden-import=websockets",
            # 폐기된 Qt 잔재 — .venv 에 남아 PyInstaller 가 끌어들이면 수백MB 낭비. 명시 제외.
            "--exclude-module=PyQt5",
            "--exclude-module=PyQt6",
            "--exclude-module=PySide2",
            "--exclude-module=PySide6",
            # 학습 전용 무거운 의존(추론 미사용) — 끌려오면 제외(없으면 무해).
            "--exclude-module=matplotlib",
            "--exclude-module=tensorboard",
        ])

    # 콘솔 모드 설정
    if console_mode:
        options.append("--console")
        print("빌드 모드: 콘솔 모드 (에러 메시지 확인 가능)")
    else:
        options.append("--windowed")
        print("빌드 모드: GUI 모드 (콘솔 창 숨김)")

    print("=" * 50)
    print(f"{exe_name} onedir 빌드 시작")
    print("=" * 50)

    try:
        PyInstaller.__main__.run(options)
        print("\n빌드 완료!")
        print(f"dist/{exe_name}/ 폴더를 통째로 배포하세요(zip).")
        _print_deploy_guide(exe_name)
    except Exception as e:
        print(f"\n빌드 실패: {e}")
        sys.exit(1)


def _print_deploy_guide(exe_name: str):
    """배포 안내 (onedir)"""
    print("\n" + "=" * 50)
    print(f"배포: dist/{exe_name}/ 폴더 전체를 zip 해서 전달")
    print(f"사용자는 압축을 풀고 {exe_name}.exe 를 실행하면 됩니다(추가 설치 불필요).")
    print("")
    print("폴더에 함께 들어가는 것(자동 동봉):")
    print("  - _internal/        파이썬 런타임 + torch+CUDA + 라이브러리")
    print("  - GPT-SoVITS/       TTS 추론 코드·사전학습 모델·v2Pro 가중치")
    print("  - TTS_Models/       캐릭터 음성 모델")
    print("  - main/static/, system_prompt/, config.json(있으면)")
    print("")
    print("※ config.json 은 API 키가 들어가므로 배포 전 점검(키 비우거나 안내).")
    print("※ GPU 가속(GPT-SoVITS)은 사용자 PC 에 NVIDIA 드라이버가 있어야 최적.")
    print("   드라이버/GPU 없으면 자동으로 CPU(느림) 또는 pyttsx3 폴백.")
    print("=" * 50)


def build_main():
    """메인 프로그램 빌드"""
    build_exe("run.py", "Javis", console_mode=True)


if __name__ == "__main__":
    build_main()
