# -*- coding: utf-8 -*-
"""건강 데이터 폴더 감시 — Health Connect 예약 내보내기를 스스로 주워 온다.

폰의 Health Connect 가 매일 구글 드라이브로 zip 을 내보내고, PC 의 Google Drive
데스크톱이 그걸 로컬 폴더에 내려놓는다. 이 모듈은 그 폴더를 지켜보다 새 파일이
생기면 임포터를 돌린다.

**파일 이름으로 찾지 않는다.** AOSP 소스 기준으로 기본 이름은 최초 설정 때만
`Health Connect.zip` 이고, 저장 위치를 다시 고르면 `Health Connect (1).zip` 처럼
번호가 붙는다. 게다가 이름이 지역화된다(한국어 기기에서는 `헬스 커넥트.zip`).
그래서 **확장자와 수정 시각만** 본다.

재-import 는 원리적으로 안전하다 — `(source, ext_id)` 유니크 인덱스가 막는다.
그래도 처리한 파일의 지문을 남기는 이유는 정확성이 아니라 **조용함**이다.
안 남기면 앱을 켤 때마다 "0건 추가" 알림이 뜬다.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

WATCH_EXT = (".zip", ".db", ".sqlite", ".sqlite3")
MIN_INTERVAL_MIN = 5            # 이보다 자주 보는 건 의미가 없다(내보내기는 하루 1회다)
MAX_DEPTH = 2                   # 드라이브 폴더 한두 겹만. 통째로 훑을 일이 아니다
SETTLE_SEC = 20                 # 동기화 중인 파일을 반쯤 읽지 않도록 크기가 멎기를 기다린다


class HealthWatcher(object):
    """폴더 하나를 주기적으로 본다. 새 파일이 있으면 `on_file(path)` 를 부른다.

    스레드는 하나고 데몬이다. 예외가 스레드를 죽이지 못하게 루프 전체를 감싼다 —
    죽으면 아무 말 없이 감시가 멈추고, 사용자는 몇 주 뒤에나 알아챈다.
    """

    def __init__(self, state_dir: str, on_file: Callable[[str], Any]):
        self.state_dir = state_dir
        self.on_file = on_file
        self.folder = ""
        self.interval_min = 30
        self.enabled = False
        self.last_check = 0.0
        self.last_error = ""
        self.last_result = ""
        self._seen: Dict[str, List[float]] = self._load()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ── 지문 저장 ────────────────────────────────────────────────────────────
    @property
    def _seen_path(self) -> str:
        return os.path.join(self.state_dir, "health_watch_seen.json")

    def _load(self) -> Dict[str, List[float]]:
        try:
            with open(self._seen_path, "r", encoding="utf-8") as fh:
                got = json.load(fh)
            return got if isinstance(got, dict) else {}
        except Exception:
            return {}

    def _save(self) -> None:
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            tmp = self._seen_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._seen, fh)
            os.replace(tmp, self._seen_path)      # 반쯤 쓰인 파일을 남기지 않는다
        except Exception as e:
            logger.warning("health_watch: 지문 저장 실패: %s", e)

    # ── 설정 ────────────────────────────────────────────────────────────────
    def configure(self, enabled=None, folder=None, interval_min=None) -> Dict[str, Any]:
        if folder is not None:
            new = str(folder or "").strip()
            if new != self.folder:
                self.last_error = ""
                self.last_result = ""
            self.folder = new
            # **지금 바로 말한다.** 첫 순회까지 기다리면(최소 5분) 그동안 화면은
            # "30분마다 봅니다" 라고 거짓 안심을 준다.
            if new and not os.path.isdir(new):
                self.last_error = "폴더를 찾을 수 없습니다: %s" % new
        if interval_min is not None:
            try:
                self.interval_min = max(MIN_INTERVAL_MIN, int(interval_min))
            except (TypeError, ValueError):
                pass
        if enabled is not None:
            self.enabled = bool(enabled)
        self._wake.set()                          # 다음 순회를 기다리지 않고 바로 반영
        return self.status()

    def status(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "folder": self.folder,
                "interval_min": self.interval_min,
                "alive": bool(self._thread and self._thread.is_alive()),
                "last_check": self.last_check, "last_error": self.last_error,
                "last_result": self.last_result, "seen": len(self._seen)}

    # ── 실행 ────────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="health-watch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.enabled and self.folder:
                    self.scan_once()
            except Exception as e:
                # 여기서 새면 감시가 조용히 멈춘다. 사유를 남기고 계속 돈다.
                self.last_error = str(e)
                logger.error("health_watch 순회 실패: %s", e, exc_info=True)
            self._wake.wait(max(MIN_INTERVAL_MIN, self.interval_min) * 60)
            self._wake.clear()

    def candidates(self) -> List[str]:
        """감시 폴더에서 읽을 만한 파일. 이름이 아니라 **확장자**로 고른다."""
        out: List[str] = []
        root = self.folder
        if not root or not os.path.isdir(root):
            return out
        base = root.rstrip(chr(92) + chr(47)).count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root):
            if dirpath.count(os.sep) - base >= MAX_DEPTH:
                dirnames[:] = []
                continue
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() in WATCH_EXT:
                    out.append(os.path.join(dirpath, fn))
        return sorted(out)

    def _fresh(self, path: str) -> Optional[List[float]]:
        """이 파일이 처음 보는 것인가. 아니면 None."""
        try:
            st = os.stat(path)
        except OSError:
            return None
        sig = [round(st.st_mtime, 3), float(st.st_size)]
        old = self._seen.get(path)
        if old and abs(old[0] - sig[0]) < 0.01 and old[1] == sig[1]:
            return None
        return sig

    def scan_once(self) -> Dict[str, Any]:
        """한 번 훑는다. 처리한 파일 수와 사유를 돌려준다."""
        self.last_check = time.time()
        if not self.folder:
            self.last_error = "감시할 폴더가 지정되지 않았습니다."
            return {"ok": False, "reason": self.last_error}
        if not os.path.isdir(self.folder):
            self.last_error = "폴더를 찾을 수 없습니다: %s" % self.folder
            return {"ok": False, "reason": self.last_error}
        self.last_error = ""

        done = []
        for path in self.candidates():
            sig = self._fresh(path)
            if sig is None:
                continue
            # 드라이브가 아직 내려받는 중일 수 있다. 크기가 멎을 때까지 잠깐 본다 —
            # 반쯤 받은 zip 을 읽으면 '손상' 으로 보고하고 그 파일을 처리한 것으로 쳐 버린다.
            if not self._settled(path):
                continue
            try:
                self.on_file(path)
            except Exception as e:
                self.last_error = "%s 처리 실패: %s" % (os.path.basename(path), e)
                logger.error("health_watch: %s", self.last_error, exc_info=True)
                continue
            self._seen[path] = sig
            done.append(path)
        if done:
            self._save()
        return {"ok": True, "handled": len(done),
                "files": [os.path.basename(p) for p in done]}

    def _settled(self, path: str) -> bool:
        """다 받아졌나. **두 번 연속 크기가 같으면** 그렇다고 본다.

        루프가 끝났다는 이유로 False 를 돌려주면 안 된다 — 그러면 멀쩡히 멎어 있는
        파일도 영영 처리되지 않는다(실측: 새 파일 handled=0). False 는 '계속 자라는
        중' 일 때만이고, 그때는 다음 순회에서 다시 본다.
        """
        try:
            a = os.path.getsize(path)
        except OSError:
            return False
        if SETTLE_SEC <= 0:
            return True
        deadline = time.time() + SETTLE_SEC
        while not self._stop.is_set():
            self._stop.wait(min(2.0, float(SETTLE_SEC)))
            try:
                b = os.path.getsize(path)
            except OSError:
                return False
            if b == a:
                return True
            a = b
            if time.time() >= deadline:
                return False
