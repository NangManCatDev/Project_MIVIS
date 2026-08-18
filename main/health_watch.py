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

이 파일의 1번 실패 모드는 **조용히 멈추는 것**이다. 몇 주 뒤에나 알아챈다.
그래서 셋을 원칙으로 둔다.
  ① 실패한 파일은 **지문에 남기지 않는다.** 남기면 그 스냅샷은 영영 다시 안 읽힌다.
  ② 성공하지 않은 순회는 **성공처럼 보이는 문장을 남기지 않는다.**
  ③ 스레드가 죽을 수 있는 자리를 남기지 않는다 — 대기까지 try 안에 넣는다.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

WATCH_EXT = (".zip", ".db", ".sqlite", ".sqlite3")
MIN_INTERVAL_MIN = 5            # 이보다 자주 보는 건 의미가 없다(내보내기는 하루 1회다)
MAX_INTERVAL_MIN = 24 * 60      # 상한이 없으면 Event.wait 이 OverflowError 로 스레드를 죽인다
MAX_DEPTH = 2                   # 드라이브 폴더 한두 겹만. 통째로 훑을 일이 아니다
SETTLE_SEC = 20                 # 동기화 중인 파일을 반쯤 읽지 않도록 크기가 멎기를 기다린다

# Windows 클라우드 자리표시자. Google Drive 의 '스트리밍(온라인 전용)' 파일은 로컬에
# 실체가 없는데 os.stat 은 **논리 크기**를 그대로 돌려준다. 그래서 크기가 안 변한다는
# 것만 보면 아직 안 받은 파일을 다 받은 것으로 착각하고 읽으러 간다.
_ATTR_OFFLINE = 0x1000
_ATTR_RECALL_ON_OPEN = 0x40000
_ATTR_RECALL_ON_DATA_ACCESS = 0x400000
_ATTR_PLACEHOLDER = _ATTR_OFFLINE | _ATTR_RECALL_ON_OPEN | _ATTR_RECALL_ON_DATA_ACCESS


def _is_placeholder(st) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & _ATTR_PLACEHOLDER)


class HealthWatcher(object):
    """폴더 하나를 주기적으로 본다. 새 파일이 있으면 `on_file(path)` 를 부른다.

    `on_file` 이 **예외를 올리면 그 파일은 처리되지 않은 것으로 남는다** — 다음 순회에
    다시 시도하고, 사유가 상태에 남아 화면이 빨갛게 바뀐다. 호출자는 실패를 삼키지 말고
    올려야 한다.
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
        self.last_ok = 0.0          # **성공적으로** 끝난 마지막 순회
        self._seen: Dict[str, List[float]] = self._load()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.RLock()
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
        with self._lock:
            if folder is not None:
                new = str(folder or "").strip()
                if new != self.folder:
                    self.last_error = ""
                    self.last_result = ""
                    self.last_ok = 0.0
                self.folder = new
                # **지금 바로 말한다.** 첫 순회까지 기다리면(최소 5분) 그동안 화면은
                # "30분마다 봅니다" 라고 거짓 안심을 준다.
                if new and not os.path.isdir(new):
                    self.last_error = "폴더를 찾을 수 없습니다: %s" % new
            if interval_min is not None:
                try:
                    n = int(interval_min)
                except (TypeError, ValueError):
                    n = self.interval_min
                # 상한이 없으면 config 에 밀리초를 적는 것만으로 Event.wait 이
                # OverflowError 를 던져 스레드가 조용히 끝난다(실측).
                self.interval_min = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, n))
            if enabled is not None:
                self.enabled = bool(enabled)
        self._wake.set()                          # 다음 순회를 기다리지 않고 바로 반영
        return self.status()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {"enabled": self.enabled, "folder": self.folder,
                    "interval_min": self.interval_min,
                    "alive": bool(self._thread and self._thread.is_alive()),
                    "last_check": self.last_check, "last_ok": self.last_ok,
                    "last_error": self.last_error, "last_result": self.last_result,
                    "seen": len(self._seen)}

    # ── 실행 ────────────────────────────────────────────────────────────────
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return                            # 이미 돈다. 두 개를 만들지 않는다.
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="health-watch")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            # **대기까지 try 안에 둔다.** 밖에 두면 여기서 터질 때 except 도 로그도 타지
            # 않고 while 을 빠져나가 스레드가 말없이 끝난다.
            try:
                if self.enabled and self.folder:
                    self.scan_once()
                wait_min = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, self.interval_min))
                self._wake.wait(wait_min * 60)
                self._wake.clear()
            except Exception as e:
                self.last_error = str(e)
                logger.error("health_watch 순회 실패: %s", e, exc_info=True)
                self._stop.wait(60)               # 폭주하지 않게 한 박자 쉰다

    def candidates(self) -> List[str]:
        """감시 폴더에서 읽을 만한 파일. 이름이 아니라 **확장자**로 고른다.

        열거 자체가 실패하는 경우(드라이브 로그아웃, 권한 없음)를 삼키면 '정상, 새 파일
        없음' 과 구분이 안 된다. onerror 로 받아 사유를 남긴다.
        """
        out: List[str] = []
        root = self.folder
        if not root or not os.path.isdir(root):
            return out
        errs: List[OSError] = []
        base = root.rstrip(chr(92) + chr(47)).count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root, onerror=errs.append):
            if dirpath.count(os.sep) - base >= MAX_DEPTH:
                dirnames[:] = []
                continue
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() in WATCH_EXT:
                    out.append(os.path.join(dirpath, fn))
        if errs:
            self.last_error = "폴더를 훑는 중 오류: %s" % errs[0]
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
            return {"ok": False, "handled": 0, "files": [], "reason": self.last_error}
        if not os.path.isdir(self.folder):
            self.last_error = "폴더를 찾을 수 없습니다: %s" % self.folder
            return {"ok": False, "handled": 0, "files": [], "reason": self.last_error}
        self.last_error = ""

        started_folder = self.folder      # 순회 도중 폴더가 바뀌면 이 순회는 낡은 것이다
        done: List[str] = []
        failed: List[Tuple[str, str]] = []
        pending: List[Tuple[str, str]] = []
        for path in self.candidates():
            if self._stop.is_set() or not self.enabled or self.folder != started_folder:
                break                             # 꺼지거나 폴더가 바뀌면 즉시 멈춘다
            sig = self._fresh(path)
            if sig is None:
                continue
            ready, why = self._ready(path)
            if not ready:
                pending.append((os.path.basename(path), why))
                continue
            try:
                self.on_file(path)
            except Exception as e:
                # **지문에 남기지 않는다.** 남기면 그 스냅샷은 영영 다시 안 읽힌다.
                failed.append((os.path.basename(path), str(e)))
                logger.error("health_watch: %s 처리 실패: %s", path, e, exc_info=True)
                continue
            self._seen[path] = sig
            done.append(path)
        if done:
            self._save()

        names = [os.path.basename(p) for p in done]
        if failed:
            self.last_error = "%s 처리 실패: %s" % (failed[0][0], failed[0][1])
            self.last_result = ""                 # 성공처럼 읽히는 문장을 남기지 않는다
            return {"ok": False, "handled": len(done), "files": names,
                    "failed": [f[0] for f in failed], "reason": self.last_error}
        if pending:
            self.last_error = "%s: %s" % (pending[0][0], pending[0][1])
        else:
            self.last_ok = self.last_check
        return {"ok": True, "handled": len(done), "files": names,
                "pending": [p[0] for p in pending]}

    def _ready(self, path: str) -> Tuple[bool, str]:
        """읽어도 되는 파일인가. `(가능?, 사유)`

        두 가지를 본다.
          ① 클라우드 자리표시자면 아직 로컬에 실체가 없다. 크기는 멀쩡해 보인다.
          ② 아직 자라는 중이면 반쯤 받은 파일이다. 읽으면 '손상' 으로 보고하고
             **처리한 것으로 쳐 버린다** — 그게 이 자리의 최악이다.
        어느 쪽도 실패가 아니다. 다음 순회에서 다시 본다.
        """
        try:
            st = os.stat(path)
        except OSError as e:
            return False, "열 수 없습니다(%s)" % e
        if _is_placeholder(st):
            return False, "아직 내려받지 않은 파일입니다(드라이브 온라인 전용)"
        if SETTLE_SEC <= 0:
            return True, ""
        a = st.st_size
        deadline = time.time() + SETTLE_SEC
        while not self._stop.is_set():
            self._stop.wait(min(2.0, float(SETTLE_SEC)))
            try:
                b = os.path.getsize(path)
            except OSError as e:
                return False, "열 수 없습니다(%s)" % e
            if b == a:
                return True, ""                   # 두 번 연속 같으면 다 받은 것으로 본다
            a = b
            if time.time() >= deadline:
                return False, "아직 내려받는 중입니다"
        return False, "중단됨"
