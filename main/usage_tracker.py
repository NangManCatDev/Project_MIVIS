"""사용 기록 추적기 — '최근 프로젝트'(FR-PNL-08) / '자주 연 항목'(FR-PNL-09).

셸이 localStorage 에 쌓던 것을 백엔드 SQLite(jarvis_state.db)로 옮긴 모듈이다. 이유:
  · 캐시를 지워도 안 날아간다
  · **LLM 이 컨텍스트로 쓸 수 있다** — "요즘 뭐 작업했지?" 가 성립한다(summary_for_llm)
  · 세컨드 스크린 등 다른 창에서도 같은 값을 읽을 수 있다

핵심 설계 두 가지:

1) '폴더'가 아니라 '프로젝트 루트'
   방문한 경로에서 위로 올라가며 마커(.git, package.json, pyproject.toml …)를 찾아
   **그 루트를** 기록한다. `…/Project_Javis/main/static` 을 봐도 `Project_Javis` 하나로
   모이고, `.conda` 처럼 마커 없는 폴더는 애초에 프로젝트로 안 들어온다.

2) 순수 횟수가 아니라 frecency(최근성 가중)
   한 달 전에 50번 연 파일이 오늘 20번 연 파일을 영원히 이기면 패널이 죽는다.
   Firefox 방식으로 최근 방문 N건에 나이별 가중치를 매겨 합산한다.

스레드: WS 디스패치가 스레드에서 들어오므로 connection 은 check_same_thread=False +
Lock 으로 보호한다(conversation_state_tracker 와 같은 방식).
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# 프로젝트 루트로 인정할 마커. 존재만 확인하므로 비용이 거의 없다.
PROJECT_MARKERS = (
    ".git", ".hg", ".svn",
    "package.json", "pyproject.toml", "requirements.txt", "setup.py",
    "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "CMakeLists.txt",
    ".vscode", ".idea",
)
# 확장자로 판단하는 마커(솔루션/프로젝트 파일)
PROJECT_GLOBS = ("*.sln", "*.csproj", "*.xcodeproj")

MAX_WALK_UP = 12          # 루트를 찾아 올라갈 최대 깊이
HITS_PER_ITEM = 10        # frecency 계산에 쓸 최근 방문 수 (그 이상은 정리)

# 나이별 가중치 (일 단위) — Firefox frecency 의 버킷을 이 앱에 맞게 더 가파르게.
# 완만하게 두면 "60일 전 50회"가 "오늘 3회"와 동점이 돼(실측) 패널이 옛날 것으로 굳는다.
# 지금 곡선이면 오늘 3회(300) > 60일 전 10회 상한(80) 로 최근이 확실히 이기고,
# 같은 시기 안에서는 여전히 횟수가 순위를 가른다(오늘 10회=1000 > 오늘 3회=300).
_BUCKETS = ((1, 100), (4, 80), (14, 50), (31, 25), (90, 8))
_BUCKET_TAIL = 2


def _weight(age_days: float) -> int:
    for limit, w in _BUCKETS:
        if age_days <= limit:
            return w
    return _BUCKET_TAIL


def _key(path: str) -> str:
    """대소문자·구분자 차이를 흡수한 비교용 키(Windows 대응)."""
    return os.path.normcase(os.path.abspath(str(path)))


def _excluded_as_root(p: Path) -> bool:
    """프로젝트 루트로 인정하면 안 되는 곳.

    홈 디렉터리에 `.vscode` 가 있는 건 아주 흔하다(실측: 이 PC 의 C:\\Users\\1 에 존재).
    그대로 두면 `~/.conda` 같은 아무 폴더나 '최근 프로젝트: 1' 로 올라온다.
    """
    try:
        if p.parent == p:                       # 드라이브 루트 (C:\, /)
            return True
        if _key(p) == _key(Path.home()):        # 홈 디렉터리
            return True
        name = os.path.normcase(p.name)
        if name in ("users", "documents and settings", "windows",
                    "program files", "program files (x86)", "programdata"):
            return True
    except Exception:
        return True
    return False


def find_project_root(path: str) -> Optional[str]:
    """path 에서 위로 올라가며 첫 프로젝트 루트를 찾는다. 없으면 None.

    파일이면 그 부모부터 시작한다. 존재하지 않는 경로도 부모를 따라 올라가 본다
    (에이전트가 읽은 경로가 이미 사라졌을 수 있다).
    """
    try:
        p = Path(path)
        if p.is_file():
            p = p.parent
        elif not p.exists():
            p = p.parent
        p = p.resolve()
    except Exception:
        return None

    for _ in range(MAX_WALK_UP):
        try:
            if not _excluded_as_root(p):
                for m in PROJECT_MARKERS:
                    if (p / m).exists():
                        return str(p)
                for g in PROJECT_GLOBS:
                    if next(p.glob(g), None) is not None:
                        return str(p)
        except (OSError, PermissionError):
            return None
        if p.parent == p:          # 드라이브 루트 도달
            return None
        p = p.parent
    return None


class UsageTracker:
    """사용 기록 저장/조회. 실패는 전부 삼킨다 — 이 기능 때문에 앱이 죽으면 안 된다."""

    def __init__(self, db_path: str = "jarvis_state.db"):
        self.db_path = Path(db_path)
        self.conn: Optional[sqlite3.Connection] = None
        self._lock = threading.Lock()
        self._init_db()

    # ── 스키마 ──────────────────────────────────────────────────────────────
    def _init_db(self) -> None:
        try:
            self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
            self.conn.row_factory = sqlite3.Row
            cur = self.conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS usage_items (
                    key        TEXT PRIMARY KEY,     -- 정규화 경로(비교용)
                    path       TEXT NOT NULL,        -- 표시용 원본 경로
                    kind       TEXT NOT NULL,        -- project | file | app
                    name       TEXT,
                    project    TEXT,                 -- file 이 속한 프로젝트 루트
                    hits       INTEGER NOT NULL DEFAULT 0,
                    last_at    REAL NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS usage_hits (
                    id  INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT NOT NULL,
                    at  REAL NOT NULL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_usage_hits_key ON usage_hits(key, at DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_usage_items_kind ON usage_items(kind, last_at DESC)")
            self.conn.commit()
            logger.info("사용 기록 추적기 초기화: %s", self.db_path)
        except Exception as e:
            logger.error("usage_tracker 초기화 실패: %s", e)
            self.conn = None

    # ── 기록 ────────────────────────────────────────────────────────────────
    def note(self, kind: str, path: str, name: str = "") -> None:
        """사용 1회 기록.

        kind: folder | file | cwd | agent_read | app
          · folder/cwd/agent_read/file → 프로젝트 루트를 찾아 project 항목을 갱신
          · file/agent_read            → 그 파일 자체도 '자주 연 항목' 후보로 기록
          · app                        → path 를 'app:<id>' 로 주고 앱 실행을 기록
        """
        if not self.conn or not path:
            return
        try:
            now = time.time()
            if kind == "app":
                self._touch("app", str(path), name or str(path), None, now)
                return

            root = find_project_root(path)
            if root:
                self._touch("project", root, os.path.basename(root.rstrip("\\/")) or root, None, now)

            if kind in ("file", "agent_read"):
                p = Path(path)
                # 존재하지 않아도 기록한다(방금 지운 파일도 '최근에 본 것'이다)
                if p.suffix or p.is_file():
                    self._touch("file", str(path), name or p.name, root, now)
        except Exception as e:
            logger.debug("usage note 실패(%s %s): %s", kind, path, e)

    def _touch(self, kind: str, path: str, name: str, project: Optional[str], now: float) -> None:
        k = _key(path) if kind != "app" else "app:" + str(path)
        with self._lock:
            cur = self.conn.cursor()
            cur.execute("SELECT hits FROM usage_items WHERE key = ?", (k,))
            row = cur.fetchone()
            if row:
                cur.execute(
                    "UPDATE usage_items SET hits = hits + 1, last_at = ?, name = ?, path = ?,"
                    " project = COALESCE(?, project) WHERE key = ?",
                    (now, name, path, project, k))
            else:
                cur.execute(
                    "INSERT INTO usage_items (key, path, kind, name, project, hits, last_at, created_at)"
                    " VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                    (k, path, kind, name, project, now, now))
            cur.execute("INSERT INTO usage_hits (key, at) VALUES (?, ?)", (k, now))
            # 오래된 방문 기록 정리 — frecency 는 최근 N건만 본다
            cur.execute(
                "DELETE FROM usage_hits WHERE key = ? AND id NOT IN "
                "(SELECT id FROM usage_hits WHERE key = ? ORDER BY at DESC LIMIT ?)",
                (k, k, HITS_PER_ITEM))
            self.conn.commit()

    def seed_projects(self, roots: Iterable[str]) -> None:
        """설정에 선언된 폴더(AI 파일 접근 허용 루트 등)를 초기 항목으로 넣는다.

        첫 실행에 패널이 비어 있지 않게 하려는 것. **이미 있는 항목은 건드리지 않고**,
        새로 넣는 것도 아주 오래된 시각으로 넣어 실제 사용 기록이 항상 위로 오게 한다.
        """
        if not self.conn:
            return
        old = time.time() - 86400 * 365
        for r in roots or []:
            try:
                root = find_project_root(r) or (str(Path(r).resolve()) if Path(r).is_dir() else None)
                if not root:
                    continue
                k = _key(root)
                with self._lock:
                    cur = self.conn.cursor()
                    cur.execute("SELECT 1 FROM usage_items WHERE key = ?", (k,))
                    if cur.fetchone():
                        continue
                    cur.execute(
                        "INSERT INTO usage_items (key, path, kind, name, project, hits, last_at, created_at)"
                        " VALUES (?, ?, 'project', ?, NULL, 0, ?, ?)",
                        (k, root, os.path.basename(root.rstrip("\\/")) or root, old, old))
                    self.conn.commit()
            except Exception as e:
                logger.debug("seed_projects 실패(%s): %s", r, e)

    # ── 조회 ────────────────────────────────────────────────────────────────
    def _frecency(self, key: str, now: float) -> int:
        cur = self.conn.cursor()
        cur.execute("SELECT at FROM usage_hits WHERE key = ? ORDER BY at DESC LIMIT ?",
                    (key, HITS_PER_ITEM))
        return sum(_weight((now - r["at"]) / 86400.0) for r in cur.fetchall())

    def recent_projects(self, limit: int = 6) -> List[Dict[str, Any]]:
        """최근 접근 시각 순 (FR-PNL-08: 이름·경로·최근 접근 시각)."""
        if not self.conn:
            return []
        try:
            with self._lock:
                cur = self.conn.cursor()
                cur.execute(
                    "SELECT path, name, hits, last_at FROM usage_items"
                    " WHERE kind = 'project' ORDER BY last_at DESC LIMIT ?", (limit,))
                return [{"path": r["path"], "name": r["name"], "hits": r["hits"],
                         "at": r["last_at"]} for r in cur.fetchall()]
        except Exception as e:
            logger.debug("recent_projects 실패: %s", e)
            return []

    def frequent_items(self, limit: int = 6) -> List[Dict[str, Any]]:
        """frecency 순 (FR-PNL-09: 파일·폴더 혼합, 열람 순 정렬)."""
        if not self.conn:
            return []
        try:
            now = time.time()
            with self._lock:
                cur = self.conn.cursor()
                # 후보를 넉넉히 뽑아 파이썬에서 frecency 로 재정렬
                cur.execute(
                    "SELECT key, path, name, kind, project, hits, last_at FROM usage_items"
                    " WHERE kind IN ('file', 'app') ORDER BY last_at DESC LIMIT 60")
                rows = cur.fetchall()
                out = []
                for r in rows:
                    out.append({
                        "path": r["path"], "name": r["name"], "kind": r["kind"],
                        "project": r["project"], "hits": r["hits"], "at": r["last_at"],
                        "score": self._frecency(r["key"], now),
                    })
            out.sort(key=lambda x: (-x["score"], -x["at"]))
            return out[:limit]
        except Exception as e:
            logger.debug("frequent_items 실패: %s", e)
            return []

    def snapshot(self, limit: int = 6) -> Dict[str, Any]:
        return {"projects": self.recent_projects(limit), "frequent": self.frequent_items(limit)}

    def clear(self, kind: str = "") -> None:
        """비우기 버튼용. kind 가 비면 전부."""
        if not self.conn:
            return
        try:
            with self._lock:
                cur = self.conn.cursor()
                if kind:
                    cur.execute("DELETE FROM usage_hits WHERE key IN "
                                "(SELECT key FROM usage_items WHERE kind = ?)", (kind,))
                    cur.execute("DELETE FROM usage_items WHERE kind = ?", (kind,))
                else:
                    cur.execute("DELETE FROM usage_hits")
                    cur.execute("DELETE FROM usage_items")
                self.conn.commit()
        except Exception as e:
            logger.debug("usage clear 실패: %s", e)

    # ── LLM 컨텍스트 ────────────────────────────────────────────────────────
    def summary_for_llm(self, projects: int = 3, files: int = 3, who: str = "선생님") -> str:
        """다음 턴 system_suffix 에 붙일 '요즘 작업' 블록.

        이게 이 모듈을 백엔드로 옮긴 가장 큰 이유다 — 화면에만 있으면 AI 는 모른다.
        경로 전체는 길고 민감하니 이름 위주로 짧게 넣는다.
        """
        try:
            ps = self.recent_projects(projects)
            fs = self.frequent_items(files)
            if not ps and not fs:
                return ""
            lines = []
            if ps:
                lines.append("- 최근 작업 폴더: " + ", ".join(p["name"] for p in ps))
            if fs:
                lines.append("- 자주 여는 항목: " + ", ".join(f["name"] for f in fs))
            return ("\n\n[" + (who or "선생님") + "의 최근 작업 맥락]\n" + "\n".join(lines) +
                    "\n(참고용입니다. 묻지 않으면 먼저 나열하지 마세요. 경로가 필요하면 물어보세요.)")
        except Exception:
            return ""

    def close(self) -> None:
        try:
            if self.conn:
                self.conn.close()
        except Exception:
            pass
        self.conn = None
