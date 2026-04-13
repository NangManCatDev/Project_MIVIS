"""
.exe 빌드 스크립트
사용법: python build_exe.py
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

        # pathlib의 위치 확인
        pathlib_path = Path(spec.origin)

        # site-packages에 있는지 확인 (외부 패키지)
        # 표준 라이브러리는 보통 Lib 폴더에 있음
        if 'site-packages' in str(pathlib_path) or 'dist-packages' in str(pathlib_path):
            print("경고: 오래된 pathlib backport 패키지가 설치되어 있습니다.")
            print(f"위치: {pathlib_path}")
            print("다음 명령어로 제거하세요:")
            print("  python.exe -m pip uninstall pathlib -y")
            return False
    except Exception:
        # 확인 실패 시 그냥 진행 (표준 라이브러리일 가능성이 높음)
        pass
    return True


def _add_data(src: str, dst: str) -> str:
    """플랫폼에 맞는 --add-data 옵션 문자열 생성"""
    sep = ";" if sys.platform == "win32" else ":"
    return f"--add-data={src}{sep}{dst}"


def build_exe(script_name: str = "run.py", exe_name: str = "Javis", console_mode: bool = True):
    """실행 파일 빌드

    Args:
        script_name: 빌드할 스크립트 파일명
        exe_name: 생성될 실행 파일 이름
        console_mode: True면 콘솔 창 표시, False면 콘솔 창 숨김 (GUI 모드)
    """
    # pathlib 충돌 확인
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

    # config.json - exe와 같은 폴더에 없으면 번들에서 기본값 제공
    if (root / "config.json").exists():
        data_options.append(_add_data("config.json", "."))

    # main/static - webview용 HTML/CSS/JS
    if (root / "main" / "static").exists():
        data_options.append(_add_data("main/static", "main/static"))

    # system_prompt - 시스템 프롬프트 txt 파일들
    if (root / "system_prompt").exists():
        data_options.append(_add_data("system_prompt", "system_prompt"))

    # --- PyInstaller 옵션 ---
    options = [
        str(script_path),
        f"--name={exe_name}",
        "--onefile",
        "--clean",
        "--noconfirm",
    ] + data_options

    # 디버그 인터페이스 관련 import (debug.py 빌드 시에만)
    if script_name == "debug.py":
        options.extend([
            "--hidden-import=debug_interface",
            "--hidden-import=debug_interface.interfaces",
            "--hidden-import=debug_interface.config",
            "--hidden-import=debug_interface.app",
            "--hidden-import=debug_interface.gui",
        ])

    # 메인 애플리케이션 관련 import (run.py 빌드 시에만)
    if script_name == "run.py":
        options.extend([
            "--hidden-import=main",
            "--hidden-import=main.app",
            "--hidden-import=main.gui",
            "--hidden-import=main.webview_gui",
            "--hidden-import=main.voice",
            "--hidden-import=main.llm_client",
            "--hidden-import=main.prompt_manager",
            "--hidden-import=main.calendar_service",
            "--hidden-import=main.calendar_client",
            "--hidden-import=main.location_service",
            "--hidden-import=main.naver_api_client",
            "--hidden-import=main.transport_service",
            "--hidden-import=main.conversation_state_tracker",
            "--hidden-import=main.utterance_decision_engine",
            "--hidden-import=main.event_based_trigger",
            "--hidden-import=main.followup_analyzer",
            "--hidden-import=main.user_mode",
            # speech / tts
            "--hidden-import=speech_recognition",
            "--hidden-import=pyttsx3",
            "--hidden-import=pyttsx3.drivers",
            "--hidden-import=pyttsx3.drivers.sapi5",
            # LLM
            "--hidden-import=openai",
            "--hidden-import=anthropic",
            # webview (pywebview)
            "--hidden-import=webview",
            "--hidden-import=webview.platforms.winforms",
            "--collect-data=webview",
        ])

    # 블루투스 / 시리얼 관련 import
    options.extend([
        "--hidden-import=serial",
        "--hidden-import=serial.tools.list_ports",
        "--hidden-import=serial.tools.list_ports_windows",
    ])

    # 콘솔 모드 설정
    if console_mode:
        options.append("--console")
        print("빌드 모드: 콘솔 모드 (에러 메시지 확인 가능)")
    else:
        options.append("--windowed")
        print("빌드 모드: GUI 모드 (콘솔 창 숨김)")

    print("=" * 50)
    print(f"{exe_name} .exe 빌드 시작")
    print("=" * 50)

    try:
        PyInstaller.__main__.run(options)
        print(f"\n빌드 완료!")
        print(f"dist 폴더에서 {exe_name}.exe 파일을 확인하세요.")
        _print_deploy_guide(exe_name)
    except Exception as e:
        print(f"\n빌드 실패: {e}")
        sys.exit(1)


def _print_deploy_guide(exe_name: str):
    """외부 배포 시 필요한 파일 안내"""
    print("\n" + "=" * 50)
    print(f"{exe_name}.exe 외부 실행을 위해 같은 폴더에 복사할 파일:")
    print("  - config.json          (API 키 등 설정)")
    print("  - credentials.json     (구글 캘린더 OAuth, 선택)")
    print("  - token.json           (구글 캘린더 토큰, 선택)")
    print("  - system_prompt/       (프롬프트 커스터마이징, 선택)")
    print("")
    print("※ config.json / system_prompt/ 가 없으면 번들 기본값을 사용합니다.")
    print("=" * 50)


def build_main():
    """메인 프로그램 빌드"""
    build_exe("run.py", "Javis", console_mode=True)


def build_debug():
    """디버그 인터페이스 빌드"""
    build_exe("debug.py", "Javis_Debug", console_mode=True)


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "debug":
        build_debug()
    else:
        build_main()
        print("\n" + "=" * 50)
        print("디버그 인터페이스를 빌드하려면:")
        print("  python build_exe.py debug")
        print("=" * 50)
