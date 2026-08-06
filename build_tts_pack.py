"""
MIVIS TTS 팩 생성 스크립트
사용법: python build_tts_pack.py

경량 배포(Electron + torch 없는 backend exe, pyttsx3)에 '고품질 음성(GPT-SoVITS)'을
원하는 사용자만 추가할 수 있게, backend.py 를 그대로 돌릴 수 있는 '완전한 Python 환경 팩'을
만든다. 결과: dist_tts/MivisTTS/ (zip 으로 배포 — 호스팅은 추후).

왜 .venv 통째인가:
  GPT-SoVITS 추론은 torch 빌드에 민감하다(+cu128 필수, +cpu satisfied 함정). 사용자 PC 의
  임의 torch 에 의존하면 깨지므로, '현재 검증된 .venv'를 통째 복사해 버전을 고정한다
  (= 개발자가 실제로 쓰는 그 버전). torch==2.9.1+cu128 등.

구성(MivisTTS/):
  python/        ← 현 .venv 통째(python.exe + torch + 전체 deps)
  GPT-SoVITS/    ← 추론 필수 하위만(코어+pretrained, v2Pro 가중치, tools)
  TTS_Models/    ← 캐릭터 음성 모델
  main/          ← 앱 소스(backend 가 import)
  backend.py     ← 진입(electron_poc/backend.py 사본)
  config.json    ← (있으면 사본 — 런타임엔 앱 config 가 우선이지만 단독 실행 대비)

런타임: main.js 가 이 팩을 감지하면 <팩>/python/python.exe 로 <팩>/backend.py 를
실행한다(frozen 아님 → backend.py 의 ROOT=__file__.parent.parent=<팩>, sys.path 에 추가).
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"

# 팩 폴더 이름. 앱 이름이 JARVIS 이던 시절 만든 팩은 'JavisTTS' 다 — 수 GB 라 다시 만들게
# 하지 않고, 이미 있으면 그 자리를 계속 쓴다(신규 생성만 새 이름).
# main/app.py PACK_NAMES · electron_poc/main.js PACK_NAMES 와 같은 순서.
_PACK_NAMES = ("MivisTTS", "JavisTTS")
_DIST = ROOT / "dist_tts"
OUT = next((_DIST / n for n in _PACK_NAMES if (_DIST / n).exists()), _DIST / _PACK_NAMES[0])

# GPT-SoVITS 추론 필수 하위(화이트리스트). venv311·logs·TEMP·token.json·db 등 거대/민감
# 항목은 제외(이전 onedir 빌드에서 검증한 목록과 동일).
_GPT_SOVITS_INCLUDE = [
    "GPT_SoVITS",            # 추론 코드 트리 + pretrained_models (동적 import 보존 위해 통째)
    "GPT_weights_v2Pro",
    "SoVITS_weights_v2Pro",
    "tools",
    "configs",
]

# 버전 고정 검증용(현재 검증 버전). 어긋나면 경고만(빌드는 계속).
_EXPECT = {"torch": "2.9.1+cu128"}


def _copytree(src: Path, dst: Path, label: str):
    if not src.exists():
        print(f"  (없음, 건너뜀): {label}")
        return False
    print(f"  복사: {label} ...", flush=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)
    return True


def build():
    if not VENV.exists():
        print(f"오류: .venv 를 찾을 수 없습니다: {VENV}")
        sys.exit(1)

    # 이전 산출물 정리.
    # ⚠ 팩 폴더에는 앱 상태(jarvis_state.db — 대화 기록·세션·사용 기록)가 config.json 옆에
    #   같이 산다. rmtree 로 그냥 지우면 **대화 기록이 통째로 날아간다.** 살려 두었다가
    #   새 팩에 되돌려 놓는다.
    #   config.json 도 마찬가지다 — 백엔드가 **여기 있는 파일**을 정본으로 읽고 쓴다
    #   (app.py 가 __file__ 기준으로 잡는다). 지우면 API 키·사용자 정보·디스플레이 설정이
    #   레포 루트의 낡은 사본으로 되돌아간다.
    keep = {}
    if OUT.exists():
        for name in ("jarvis_state.db", "config.json"):
            f = OUT / name
            if f.exists():
                try:
                    keep[name] = f.read_bytes()
                    print(f"  보존: {name} ({len(keep[name]) / 1024:.0f} KB)")
                except Exception as e:
                    print(f"  경고: {name} 보존 실패 — {e}")
        print(f"이전 {OUT.relative_to(ROOT)} 정리 ...", flush=True)
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, blob in keep.items():
        try:
            (OUT / name).write_bytes(blob)
            print(f"  복원: {name}")
        except Exception as e:
            print(f"  경고: {name} 복원 실패 — {e}")

    print("=" * 56)
    print(f"{OUT.name} 팩 생성 시작 (현 .venv 통째 — 버전 고정)")
    print("=" * 56)

    # 1) .venv 통째 → <팩>/python/
    _copytree(VENV, OUT / "python", ".venv → python/")

    # 2) GPT-SoVITS 추론 필수 하위
    gs_src = ROOT / "GPT-SoVITS"
    if gs_src.exists():
        for item in _GPT_SOVITS_INCLUDE:
            _copytree(gs_src / item, OUT / "GPT-SoVITS" / item, f"GPT-SoVITS/{item}")
    else:
        print("  경고: GPT-SoVITS 폴더 없음 — TTS 팩이 동작하지 않습니다.")

    # 3) TTS_Models / main 소스 / system_prompt / backend.py / config.json
    _copytree(ROOT / "TTS_Models", OUT / "TTS_Models", "TTS_Models")
    _copytree(ROOT / "main", OUT / "main", "main (앱 소스)")
    # system_prompt: BDI 템플릿 등(없으면 BDI 래핑이 기본 폴백 — 개발 환경과 맞추려 동봉).
    _copytree(ROOT / "system_prompt", OUT / "system_prompt", "system_prompt")
    shutil.copy2(ROOT / "electron_poc" / "backend.py", OUT / "backend.py")
    print("  복사: backend.py")
    # config.json 은 **없을 때만** 씨앗을 넣는다. 위 keep 으로 되살아났으면 그게 정본이므로
    # 절대 덮어쓰지 않는다(덮어쓰면 그동안의 설정이 통째로 사라진다).
    if not (OUT / "config.json").exists() and (ROOT / "config.json").exists():
        shutil.copy2(ROOT / "config.json", OUT / "config.json")
        print("  복사: config.json (신규)")
    elif (OUT / "config.json").exists():
        print("  유지: config.json (기존 설정 보존)")

    # 4) 버전 핀 검증 + lock 기록
    py = OUT / "python" / "Scripts" / "python.exe"
    if not py.exists():
        py = OUT / "python" / "python.exe"
    _verify_and_lock(py)

    print("\n팩 생성 완료: %s" % OUT)
    print("배포: 이 폴더를 zip 해서 전달(호스팅은 추후). 사용자는 압축을 풀고 앱 설정에서")
    print(f"'고품질 음성 설치 → 폴더 선택'으로 {OUT.name} 폴더를 지정하면 됩니다.")


def _verify_and_lock(py: Path):
    """팩 python 으로 torch 버전을 확인(핀 검증)하고 requirements-tts.lock 을 출력."""
    if not py.exists():
        print(f"  경고: 팩 python.exe 를 못 찾음({py}) — 버전 검증 생략")
        return
    print("\n버전 핀 검증 (팩 python 으로 torch import) ...", flush=True)
    try:
        out = subprocess.run(
            [str(py), "-c", "import torch,sys; sys.stdout.write(torch.__version__)"],
            capture_output=True, text=True, timeout=120)
        ver = (out.stdout or "").strip()
        if not ver:
            print("  경고: torch 버전 확인 실패:", (out.stderr or "")[:200])
        elif _EXPECT["torch"] not in ver:
            print(f"  ⚠ torch 버전 불일치: 팩={ver}, 기대={_EXPECT['torch']} (의도한 게 아니면 점검)")
        else:
            print(f"  OK: torch=={ver} (검증 버전 일치)")
    except Exception as e:
        print("  경고: 버전 검증 중 오류:", e)
    # lock 기록(현 .venv 의 freeze — 무엇이 들어갔는지 추적)
    try:
        fr = subprocess.run([str(py), "-m", "pip", "freeze"],
                            capture_output=True, text=True, timeout=180)
        lock = ROOT / "requirements-tts.lock"
        lock.write_text(fr.stdout or "", encoding="utf-8")
        print(f"  핀 기록: {lock} ({len((fr.stdout or '').splitlines())}개 패키지)")
    except Exception as e:
        print("  경고: lock 기록 실패:", e)


if __name__ == "__main__":
    # 한국어 Windows cp949 stdout 에서 비ASCII 출력 에러 방지.
    for _s in ("stdout", "stderr"):
        try:
            getattr(sys, _s).reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    # --sync: 앱 소스만 팩에 다시 밀어넣는다 (몇 초).
    #
    # 왜 필요한가: 팩이 설치돼 있으면 main.js 가 **팩 안의 backend.py + main/ 사본**으로
    # 백엔드를 띄운다. 그래서 레포의 main/*.py 를 고쳐도 앱에는 반영되지 않는다
    # (렌더러 main/static 은 레포에서 직접 읽으므로 즉시 반영 — 이 비대칭이 함정이다).
    # 전체 build() 는 venv·GPT-SoVITS·모델까지 복사해 오래 걸리므로 소스만 따로 동기화한다.
    if "--sync" in sys.argv:
        if not OUT.exists():
            print(f"팩이 없습니다: {OUT} — 동기화할 대상이 없습니다.")
            sys.exit(0)
        for rel in ("main", "system_prompt"):
            src = ROOT / rel
            if src.is_dir():
                _copytree(src, OUT / rel, f"{rel} → 팩")
        be = ROOT / "electron_poc" / "backend.py"
        if be.exists():
            shutil.copy2(be, OUT / "backend.py")
            print("  backend.py → 팩")
        print("동기화 완료 — 앱을 다시 실행하면 새 백엔드 코드가 적용됩니다.")
        sys.exit(0)

    build()
