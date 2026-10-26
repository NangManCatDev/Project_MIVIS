"""
Claude 구독 로그인 — MIVIS 안에서 한다(설정 → LLM → Claude 계정).

왜 필요한가: 덱에는 MIVIS 말고 아무것도 없다. 그런데 MIVIS 터미널은 명령을 한 번 돌리고 출력만 돌려주는
방식이라 대화형 `claude login` 이 안 된다. 로그인이 풀리면 덱에서 되살릴 길이 없었다.

어떻게: Agent SDK 에 딸려 오는 Claude CLI 의 `claude auth login` 을 **TTY 없이** 띄우면 CLI 는
  ① 로그인 주소를 찍고 — "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?…"
  ② 로그인 마지막 화면에 나오는 코드를 stdin 으로 기다린다 — "Paste code here if prompted >"
MIVIS 는 ①을 브라우저 탭으로 열고, 사람이 붙여 넣은 코드를 ②에 넣는다. 비밀번호·2단계 인증은 사람이
Anthropic 페이지에서 한다 — MIVIS 는 비밀번호를 보지 않는다. 자격 증명은 CLI 가 자기 자리(~/.claude)에 둔다.
잘못된 코드면 CLI 는 "Login failed: … 400" 을 찍고 바로 끝난다(재입력 없음) — 그러면 처음부터 다시 한다.

각자 자기 계정으로(사용자 원칙: 구독은 본인 로그인만, 공유 금지).
테스트는 CLAUDE_CONFIG_DIR 을 임시 폴더로 돌려 실제 로그인을 건드리지 않는다(config_dir 인자).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

URL_WAIT_SEC = 30            # 주소가 찍힐 때까지
CODE_WAIT_SEC = 90           # 코드를 넣고 CLI 가 끝날 때까지(토큰 교환)
LOGIN_TIMEOUT_SEC = 15 * 60  # 주소를 연 뒤 이만큼 아무것도 안 하면 접는다
_URL_RE = re.compile(r"https://\S+/oauth/authorize\?\S+")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # 윈도우에서 콘솔 창이 번쩍 뜨지 않게


def cli_path() -> str:
    """Agent SDK 에 딸린 claude(윈도우는 claude.exe). 없으면 PATH 의 claude."""
    try:
        import claude_agent_sdk
        d = Path(claude_agent_sdk.__file__).parent / "_bundled"
        for n in ("claude.exe", "claude"):
            if (d / n).is_file():
                return str(d / n)
    except Exception:
        pass
    return shutil.which("claude") or ""


def _cli_cmd() -> list:
    """CLI 를 띄우는 명령의 앞부분. 테스트는 가짜 CLI([python, fake.py])로 바꿔 끼운다(네트워크 없이)."""
    cli = cli_path()
    return [cli] if cli else []


def _env(config_dir: Optional[str] = None) -> Dict[str, str]:
    env = dict(os.environ)
    # CLI 가 시스템 브라우저를 열지 않게 — 덱엔 시스템 브라우저가 없고, 주소는 MIVIS 탭으로 연다.
    env["BROWSER"] = "mivis-no-browser"
    env["NO_COLOR"] = "1"
    if config_dir:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    return env


def _clean(text: str) -> str:
    return _ANSI.sub("", text or "").replace("\r", "")


def _reason(text: str) -> str:
    """CLI 출력에서 사람이 읽을 마지막 사유 한 줄. 로그인 주소(비밀 상태값 포함)는 내보내지 않는다."""
    lines = [ln.strip() for ln in _clean(text).split("\n")]
    lines = [ln.replace("Paste code here if prompted >", "").strip() for ln in lines]
    lines = [ln for ln in lines if ln and "oauth/authorize" not in ln and not ln.startswith("Opening browser")]
    return lines[-1][:200] if lines else ""


def _run(args, config_dir: Optional[str] = None, timeout: float = 30) -> subprocess.CompletedProcess:
    cli = _cli_cmd()
    if not cli:
        raise RuntimeError("Claude CLI 를 찾지 못했습니다(claude_agent_sdk 설치를 확인하세요)")
    return subprocess.run([*cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=_env(config_dir), stdin=subprocess.DEVNULL,
                          creationflags=_NO_WINDOW)


def status(config_dir: Optional[str] = None) -> Dict[str, Any]:
    """`claude auth status --json` — 세션을 열지 않고 로그인만 본다."""
    try:
        p = _run(["auth", "status", "--json"], config_dir)
        d = json.loads(p.stdout or "{}")
    except Exception as e:
        return {"ok": False, "error": "로그인 상태를 읽지 못했습니다 — %s" % e}
    return {"ok": True, "loggedIn": bool(d.get("loggedIn")), "method": str(d.get("authMethod") or ""),
            "email": str(d.get("email") or ""), "subscription": str(d.get("subscriptionType") or ""),
            "org": str(d.get("orgName") or "")}


def logout(config_dir: Optional[str] = None) -> Dict[str, Any]:
    try:
        p = _run(["auth", "logout"], config_dir)
    except Exception as e:
        return {"ok": False, "error": "로그아웃하지 못했습니다 — %s" % e}
    st = status(config_dir)
    if st.get("ok") and not st.get("loggedIn"):
        return st
    return {"ok": False, "error": _reason(p.stdout + p.stderr) or "로그아웃하지 못했습니다"}


class LoginFlow:
    """로그인 한 번. start() → 주소, submit(code) → 결과. 한 번에 하나만 돈다."""

    def __init__(self, config_dir: Optional[str] = None):
        self.config_dir = config_dir
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._buf: list = []
        self._url = ""
        self._timer: Optional[threading.Timer] = None

    # ── 안 ──
    def _text(self) -> str:
        return "".join(self._buf)

    def _reader(self, proc: subprocess.Popen):
        # readline 이 아니라 read1 — 코드 입력 안내("Paste code here… >")는 줄바꿈 없이 끝난다.
        try:
            while True:
                b = proc.stdout.read1(4096)
                if not b:
                    break
                self._buf.append(b.decode("utf-8", "replace"))
                if not self._url:
                    m = _URL_RE.search(_clean(self._text()))
                    if m:
                        self._url = m.group(0)
        except Exception:
            pass

    def _kill(self):
        p, self._proc = self._proc, None
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if p and p.poll() is None:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception:
                pass

    def running(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)

    # ── 밖 ──
    def start(self) -> Dict[str, Any]:
        with self._lock:
            self._kill()                                  # 이전 시도가 남아 있으면 접고 새로
            cli = _cli_cmd()
            if not cli:
                return {"ok": False, "error": "Claude CLI 를 찾지 못했습니다(claude_agent_sdk 설치를 확인하세요)"}
            self._buf, self._url = [], ""
            try:
                proc = subprocess.Popen([*cli, "auth", "login", "--claudeai"], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        env=_env(self.config_dir), creationflags=_NO_WINDOW)
            except Exception as e:
                return {"ok": False, "error": "로그인을 시작하지 못했습니다 — %s" % e}
            self._proc = proc
            threading.Thread(target=self._reader, args=(proc,), name="claude-login-out", daemon=True).start()
            t0 = time.monotonic()
            while not self._url and proc.poll() is None and time.monotonic() - t0 < URL_WAIT_SEC:
                time.sleep(0.1)
            if not self._url:
                why = _reason(self._text())
                self._kill()
                return {"ok": False, "error": "로그인 주소를 받지 못했습니다" + (" — " + why if why else "")}
            self._timer = threading.Timer(LOGIN_TIMEOUT_SEC, self.cancel)
            self._timer.daemon = True
            self._timer.start()
            logger.info("Claude 로그인 시작 — 주소를 탭으로 연다")
            return {"ok": True, "url": self._url}

    def submit(self, code: str) -> Dict[str, Any]:
        code = str(code or "").strip()
        if not code:
            return {"ok": False, "error": "코드를 붙여 넣어 주세요"}
        if len(code) > 2000 or "\n" in code or "\r" in code:
            return {"ok": False, "error": "코드 모양이 아닙니다 — 로그인 마지막 화면의 코드만 붙여 넣어 주세요"}
        with self._lock:
            p = self._proc
            if not p or p.poll() is not None:
                return {"ok": False, "error": "진행 중인 로그인이 없습니다 — 로그인을 다시 눌러 주세요", "restart": True}
            try:
                p.stdin.write((code + "\n").encode("utf-8"))
                p.stdin.flush()
            except Exception as e:
                self._kill()
                return {"ok": False, "error": "코드를 넘기지 못했습니다 — %s" % e, "restart": True}
            t0 = time.monotonic()
            while p.poll() is None and time.monotonic() - t0 < CODE_WAIT_SEC:
                time.sleep(0.2)
            rc = p.poll()
            time.sleep(0.2)                               # 마지막 출력이 들어올 틈
            out = self._text()
            self._kill()
        if rc is None:
            return {"ok": False, "error": "로그인 서버가 답하지 않습니다 — 다시 시도해 주세요", "restart": True}
        st = status(self.config_dir)
        if rc == 0 and st.get("ok") and st.get("loggedIn"):
            logger.info("Claude 로그인 완료 — %s", st.get("subscription") or st.get("method"))
            return st
        why = _reason(out)
        if "400" in why or "invalid" in why.lower():
            why = "코드가 맞지 않습니다(이미 쓴 코드이거나 일부만 복사됐을 수 있습니다)"
        return {"ok": False, "error": (why or "로그인하지 못했습니다") + " — 로그인을 다시 눌러 주세요", "restart": True}

    def cancel(self) -> Dict[str, Any]:
        with self._lock:
            had = self.running()
            self._kill()
        return {"ok": True, "cancelled": had}
