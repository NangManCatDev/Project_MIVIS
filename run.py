"""
MIVIS 메인 런처 (Electron).

run.py 는 다음 컴포넌트를 기동한다:
  1. Electron (electron_poc) — 창 2개를 한 프로세스가 소유한다.
       · 메인 UI    : main/static/index.html  (ui.main_display 모니터, 풀스크린 키오스크)
       · 세컨드 스크린: main/static/second.html (ui.second_display 모니터)
     Electron(main.js)이 자체적으로 MIVIS WS 백엔드(MivisApp + ws_gui, :8137)를 spawn 한다
     → 채팅/LLM/음성 + 인앱 브라우저(<webview>) + 파일탐색 + 콘솔.
  2. BDI_edu (uvicorn) — EDU Chat iframe 의 백엔드 (subprocess.Popen, port 8000, best-effort).

BDI_edu 는 자체 이벤트 루프를 가지므로 격리된 프로세스로 띄운다.
Electron 이 종료되면(또는 EXIT) 함께 정리한다.

(과거 pywebview 를 이 프로세스에서 직접 기동하던 경로는 Electron 이식 후 제거됨 — git 이력 참조.
 별도였던 run_electron.py 가 이 파일로 통합되었다.
 구 PyQt5 보조 UI(visualize_screen) 기동 경로는 세컨드 스크린을 Electron 창으로 옮기면서
 제거됐다 — MIVIS_세컨드스크린_요구사항설계서.md 참조. 디렉터리는 별도 저장소라 남아 있다.)

실행:  python run.py
"""
from __future__ import annotations

import filecmp
import json
import logging
import multiprocessing as mp
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path


log = logging.getLogger(__name__)

ROOT          = Path(__file__).resolve().parent
BDI_EDU_DIR   = ROOT / "BDI_edu"
ELECTRON_DIR  = ROOT / "electron_poc"

# 고품질 음성 팩 폴더 이름(앞이 우선). electron_poc/main.js 의 PACK_NAMES 와 같아야 한다.
_PACK_NAMES = ("MivisTTS", "JavisTTS")


def _effective_config_path() -> Path:
    """**백엔드가 실제로 읽고 쓰는** config.json.

    백엔드(backend.py)는 팩 폴더 안에서 돌고, MivisApp 은 config 를
    `Path(__file__).parent.parent / "config.json"` 으로 잡는다 — 즉 팩이 깔려 있으면
    정본은 `dist_tts/<pack>/config.json` 이지 레포 루트가 아니다.

    런처가 레포 루트만 보던 탓에 두 파일이 갈라져 있었다(실측: 6주 차이). 설정 화면에서
    디스플레이를 바꿔도 런처는 옛 파일을 읽어 아무 일이 없었다. 여기 한 곳에서 정해
    Electron(main.js configPath)과 같은 파일을 가리키게 한다.
    """
    for name in _PACK_NAMES:
        p = ROOT / "dist_tts" / name / "config.json"
        if p.exists():
            return p
    return ROOT / "config.json"


def _pack_dir() -> "Path | None":
    """설치된 TTS 팩 폴더(없으면 None). _effective_config_path 와 같은 우선순위."""
    for name in _PACK_NAMES:
        p = ROOT / "dist_tts" / name
        if (p / "backend.py").exists():
            return p
    return None


def _sync_pack_sources() -> None:
    """레포의 소스·프롬프트를 팩 안 사본으로 복사한다.

    **팩이 깔려 있으면 실행되는 코드는 레포가 아니라 팩의 사본이다.**
    electron_poc/main.js 가 팩의 backend.py 를 팩 폴더에서 spawn 하고, 그 backend.py 는
    옆에 main/ 이 있으면 그 폴더를 ROOT 로 잡아 `from main.app import MivisApp` 한다.
    즉 레포 main/ 만 고치면 그 코드는 **영영 실행되지 않는다.**

    config.json 이 정확히 같은 이유로 6주간 갈라졌던 적이 있고(_effective_config_path
    주석 참고), 소스도 같은 함정을 그대로 갖고 있었다 — 실제로 두 달치 수정이 팩에
    반영되지 않은 채 "고쳤는데 왜 그대로냐" 로 나타났다. 여기서 매 기동마다 맞춘다.

    안전:
      - 아래 targets 에 적힌 소스·프롬프트만 복사한다.
        python/ · GPT-SoVITS/ · TTS_Models/ 는 손대지 않는다.
      - 내용이 같으면 건너뛴다(팩이 수 GB 라 불필요한 쓰기를 피한다).
      - 레포에 main/ 이 없으면(배포본) 아무것도 하지 않는다.
    """
    pack = _pack_dir()
    if pack is None or not (ROOT / "main").is_dir():
        return

    copied = []
    # (레포 기준 상대경로, 패턴). system_prompt 도 같은 함정이었다 — 팩의 프롬프트가
    # 5개월 묵어 있어서, 새로 넣은 답변 규칙이 LLM 에 전달되지 않았다.
    targets = [
        ("main", ("*.py",)),
        ("main/static", ("*.js", "*.css", "*.html")),
        ("system_prompt", ("*.txt",)),
    ]
    for sub, patterns in targets:
        src_dir = ROOT / sub
        dst_dir = pack / sub
        if not src_dir.is_dir():
            continue
        dst_dir.mkdir(parents=True, exist_ok=True)
        for pattern in patterns:
            for src in sorted(src_dir.glob(pattern)):
                if not src.is_file():
                    continue
                dst = dst_dir / src.name
                try:
                    if dst.exists() and filecmp.cmp(src, dst, shallow=False):
                        continue
                    shutil.copy2(src, dst)
                    copied.append(f"{sub}/{src.name}" if sub else src.name)
                except OSError as e:
                    log.warning("팩 소스 동기화 실패 (%s): %s", src.name, e)

    if copied:
        log.info("팩 소스 동기화 — %d개 갱신: %s", len(copied), ", ".join(copied[:8])
                 + (" 외" if len(copied) > 8 else ""))


CONFIG_PATH   = _effective_config_path()
BDI_EDU_HOST  = "127.0.0.1"
BDI_EDU_PORT  = 8000


# ── 옛 환경변수 이름 호환 (앱 이름 JARVIS → MIVIS) ──────────────────────────
# 셸 프로필·작업 스케줄러·바로가기에 JARVIS_* 로 박아 둔 설정이 이름 변경만으로 조용히
# 무시되는 일을 막는다. 새 이름이 이미 있으면 그쪽이 정본.
for _k, _v in list(os.environ.items()):
    if _k.startswith("JARVIS_"):
        os.environ.setdefault("MIVIS_" + _k[len("JARVIS_"):], _v)

# ── Display assignment ──────────────────────────────────────────────────────
# 메인 UI / 세컨드 스크린을 어느 모니터에 띄울지는 **설정의 "UI 설정"** 에서 바꾼다
# (config.json 의 ui.main_display / ui.second_display).
# 환경변수 MIVIS_MAIN_DISPLAY / MIVIS_SECOND_DISPLAY 가 있으면 그 값이 우선.
# 두 인덱스 모두 Electron(main.js)이 읽어 각 BrowserWindow 를 배치한다.

def _load_display_indices() -> tuple[int, int]:
    """config.json + 환경변수에서 (main, second) 디스플레이 인덱스 결정."""
    main_idx, second_idx = 0, 1   # 기본값: primary / secondary

    try:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
            ui = cfg.get("ui", {}) if isinstance(cfg, dict) else {}
            main_idx = int(ui.get("main_display", main_idx))
            # visualize_display 는 구 PyQt5 보조 UI 시절 키 — 값 이관용 폴백으로만 읽는다.
            second_idx = int(ui.get("second_display", ui.get("visualize_display", second_idx)))
    except Exception as e:
        log.debug("config.json 디스플레이 설정 읽기 실패 — 기본값 사용: %s", e)

    # 환경변수 오버라이드 (개발자/테스트용)
    env_main = os.environ.get("MIVIS_MAIN_DISPLAY")
    env_second = os.environ.get("MIVIS_SECOND_DISPLAY") or os.environ.get("MIVIS_VS_DISPLAY")
    if env_main is not None:
        try: main_idx = int(env_main)
        except ValueError: pass
    if env_second is not None:
        try: second_idx = int(env_second)
        except ValueError: pass

    return main_idx, second_idx


MAIN_UI_DISPLAY, SECOND_UI_DISPLAY = _load_display_indices()

# 자식 프로세스(Electron, BDI_edu)가 동일 값을 읽도록 환경변수에 전파
os.environ["MIVIS_MAIN_DISPLAY"]   = str(MAIN_UI_DISPLAY)
os.environ["MIVIS_SECOND_DISPLAY"] = str(SECOND_UI_DISPLAY)
log.info("Display 할당 — main=%d, second=%d", MAIN_UI_DISPLAY, SECOND_UI_DISPLAY)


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

    우선순위: 환경변수 MIVIS_DISPLAY_MODE > config(ui.display_mode: auto/dual/single)
              > 자동감지(모니터 수) > dual 폴백(현행 동작 보존).
    """
    # 1) 환경변수 — 자식 프로세스가 부모의 결정을 그대로 따르도록 함
    env_mode = os.environ.get("MIVIS_DISPLAY_MODE", "").strip().lower()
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
os.environ["MIVIS_DISPLAY_MODE"] = DISPLAY_MODE
log.info("Display 모드 — %s", DISPLAY_MODE)


# ── 세컨드 스크린 ───────────────────────────────────────────────
# 세컨드 UI 는 더 이상 별도 프로세스가 아니다. Electron(main.js)이 메인 창과 함께
# 세컨드 BrowserWindow(main/static/second.html)를 직접 띄운다.
#   · 설계서: MIVIS_세컨드스크린_요구사항설계서.md
#   · 배치 모니터: 위 MIVIS_SECOND_DISPLAY 환경변수를 main.js 가 읽는다.
#   · 구 PyQt5 보조 UI(visualize_screen)를 기동하던 코드는 제거됐다.
#     visualize_screen/ 디렉터리 자체는 별도 저장소라 그대로 남겨 둔다(기동만 안 함).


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
    실패해도 메인 MIVIS 는 계속 진행 (Main Chat 만 동작).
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


# ── TTS API 서버 (외부 엔진) ─────────────────────────────────────────────────


def _tts_cfg() -> dict:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f).get("tts", {}) or {}
    except Exception as e:
        log.debug("config.json 읽기 실패(tts): %s", e)
        return {}


def _tts_health_url(cfg: dict) -> str:
    base = (cfg.get("api_url") or "http://localhost:9880").rstrip("/")
    if base.endswith("/tts"):
        base = base[: -len("/tts")]
    return base + "/health"


def _tts_server_alive(cfg: dict, timeout: float = 1.0) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(_tts_health_url(cfg), timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _start_tts_server() -> "subprocess.Popen | None":
    """외부 TTS 엔진 서버를 기동 (best-effort).

    `voice.py` 는 `tts.use_api_server` 가 켜져 있으면 합성을 HTTP 로 위임한다.
    그 서버를 사람이 매번 띄우게 두면 잊어버렸을 때 조용히 무음이 된다.

    실행 명령은 **설정에서 받는다** — 엔진 경로를 Javis 코드에 박지 않기 위해서다.
    엔진이 바뀌어도 이 함수는 그대로다.

        "tts": {
          "use_api_server": true,
          "api_autostart":  true,
          "api_server_cmd": ["<python.exe>", "-m", "elaina_tts.server"],
          "api_server_cwd": "<작업 디렉토리>",
          "api_server_env": {"PYTHONPATH": "<...>"}
        }
    """
    cfg = _tts_cfg()
    if not cfg.get("use_api_server"):
        return None                      # 직접 라이브러리 모드 — 서버 불필요
    if not cfg.get("api_autostart", True):
        return None
    cmd = cfg.get("api_server_cmd")
    if not cmd:
        log.warning("tts.api_server_cmd 미설정 — TTS 서버 자동 기동 생략")
        return None

    # 이미 떠 있으면 두 번 띄우지 않는다. 포트를 남이 쓰고 있어도 죽이지 않는다 —
    # 9880 은 GPT-SoVITS api.py 의 기본 포트이기도 해서, 남의 서버를 정리하면 안 된다.
    if _tts_server_alive(cfg):
        log.info("TTS 서버가 이미 응답함 — 자동 기동 생략 (%s)", cfg.get("api_url"))
        return None

    env = os.environ.copy()
    for k, v in (cfg.get("api_server_env") or {}).items():
        env[str(k)] = str(v)

    creation_flags = 0
    if os.name == "nt":
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(
            [str(c) for c in cmd],
            cwd=cfg.get("api_server_cwd") or str(ROOT),
            env=env,
            creationflags=creation_flags,
        )
    except Exception as e:
        log.error("TTS 서버 기동 실패: %s — 음성 없이 진행됨", e)
        return None

    # 모델 로드 + 웜업에 십수 초가 걸린다. Electron 기동을 막지 않고 백그라운드에서
    # 준비 상태만 감시한다. 첫 발화는 보통 그보다 한참 뒤다.
    def _watchdog(p: "subprocess.Popen") -> None:
        for _ in range(60):              # 최대 약 60초
            if p.poll() is not None:
                log.error("TTS 서버 즉시 종료됨 (exit=%s) — 음성 없이 진행됨", p.returncode)
                return
            if _tts_server_alive(cfg):
                log.info("TTS 서버 준비 완료 (%s)", cfg.get("api_url"))
                return
            time.sleep(1.0)
        log.warning("TTS 서버가 60초 내에 응답하지 않음 — 첫 발화가 폴백될 수 있음")

    threading.Thread(target=_watchdog, args=(proc,), name="tts-server-watchdog",
                     daemon=True).start()
    log.info("TTS 서버 시작 (pid=%s, %s)", proc.pid, cfg.get("api_url"))
    return proc


def _stop_tts_server(proc: "subprocess.Popen | None") -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning("TTS 서버 graceful shutdown 타임아웃 — terminate")
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
    except Exception as e:
        log.debug("TTS 서버 종료 중 오류: %s", e)


def _find_electron() -> str:
    """electron 실행 파일 경로 (electron_poc 로컬 node_modules)."""
    name = "electron.cmd" if os.name == "nt" else "electron"
    return str(ELECTRON_DIR / "node_modules" / ".bin" / name)


def main() -> None:
    """메인 진입점 — Electron(메인 UI + 세컨드 스크린) + BDI_edu 기동."""
    # 로깅을 최우선 초기화 — 이후 서브프로세스 기동 로그가 mivis.log 에 기록되도록.
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            handlers=[
                logging.FileHandler('mivis.log', encoding='utf-8'),
                logging.StreamHandler(),
            ],
        )
    log.info("Display 할당 — main=%d, second=%d", MAIN_UI_DISPLAY, SECOND_UI_DISPLAY)

    # 팩이 깔려 있으면 실행되는 코드는 팩 안의 사본이다. Electron 을 띄우기 **전에**
    # 맞춰 둔다 — 안 그러면 방금 고친 코드가 아니라 옛 사본이 뜬다.
    _sync_pack_sources()

    electron_bin = _find_electron()
    if not Path(electron_bin).exists():
        log.error("Electron 미설치 — electron_poc 에서 `npm install` 필요: %s", electron_bin)
        print("Electron 이 설치되지 않았습니다. electron_poc 에서 `npm install` 후 다시 실행하세요.")
        return

    # ── 보조 컴포넌트 (best-effort) ──
    bdi_proc = None
    try:
        bdi_proc = _start_bdi_edu()
    except Exception as e:
        log.warning("BDI_edu 기동 실패: %s", e)

    # TTS 엔진 서버는 Electron 보다 먼저 띄운다 — 모델 로드·웜업 시간을
    # Javis 부팅 시간 뒤에 숨기기 위해서다.
    tts_proc = None
    try:
        tts_proc = _start_tts_server()
    except Exception as e:
        log.warning("TTS 서버 기동 실패: %s", e)

    # ── Electron (메인 UI + 세컨드 스크린. MIVIS WS 백엔드는 main.js 가 spawn) ──
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)   # Electron 이 Node 로 실행되지 않도록 필수
    log.info("Electron 기동: %s (cwd=%s)", electron_bin, ELECTRON_DIR)

    electron = None
    try:
        electron = subprocess.Popen([electron_bin, "."], cwd=str(ELECTRON_DIR), env=env)
        electron.wait()   # 창이 닫힐 때까지(또는 EXIT) 블로킹
    except KeyboardInterrupt:
        print("\nMIVIS(Electron) 중단됨.")
    except Exception as e:
        print(f"\n오류 발생: {e}")
        print("자세한 내용은 mivis.log 파일을 확인하세요.")
        traceback.print_exc()
    finally:
        try:
            if electron is not None and electron.poll() is None:
                electron.terminate()
        except Exception:
            pass
        _stop_bdi_edu(bdi_proc)
        _stop_tts_server(tts_proc)


if __name__ == "__main__":
    mp.freeze_support()  # PyInstaller .exe 빌드 호환
    main()