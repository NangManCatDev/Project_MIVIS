"""앱 상태 파일의 **고정 위치** 결정 + 옛 위치에서의 1회 이전.

왜 고정 위치인가
----------------
상태 DB(대화 기록·세션·사용 기록)를 config.json 옆에 두면 실행 형태에 따라 위치가 바뀐다:

    개발(팩 없음)  → <레포>/jarvis_state.db
    개발(팩 설치)  → dist_tts/JavisTTS/jarvis_state.db
    배포 exe       → exe 폴더

같은 사람이 같은 대화를 이어서 하는데 팩을 깔고 빼는 것만으로 기록이 갈라진다. 게다가 팩
폴더는 `build_tts_pack.py` 가 통째로 지우고 다시 만드는 곳이라 위험하다. 그래서 실행 형태와
무관한 **사용자 데이터 폴더** 한 곳으로 못박는다.

    Windows : %APPDATA%\\MIVIS\\state.db
    macOS   : ~/Library/Application Support/MIVIS/state.db
    Linux   : $XDG_DATA_HOME/MIVIS/state.db  (기본 ~/.local/share/MIVIS)

파일명에 제품명을 넣지 않는다(`state.db`) — 폴더가 이미 제품명이고, 나중에 이름이 또 바뀌어도
파일은 그대로 둘 수 있다.

환경변수 `MIVIS_STATE_DIR` 로 통째로 덮어쓸 수 있다(테스트·포터블 실행용).
"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Iterable, List, Optional

logger = logging.getLogger(__name__)

APP_DIR_NAME = "MIVIS"
DB_FILE_NAME = "state.db"

# 옛 위치의 파일 이름(이전 대상 탐색용)
LEGACY_DB_NAME = "jarvis_state.db"


def state_dir() -> Path:
    """상태 파일을 두는 고정 폴더. 없으면 만든다."""
    override = os.environ.get("MIVIS_STATE_DIR", "").strip()
    if override:
        base = Path(override)
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / APP_DIR_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        base = (Path(xdg) if xdg else Path.home() / ".local" / "share") / APP_DIR_NAME
    try:
        base.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.warning("상태 폴더 생성 실패(%s): %s", base, e)
    return base


def state_db_path() -> Path:
    return state_dir() / DB_FILE_NAME


def user_dir() -> Path:
    """사용자 개인 자료(아바타 등). 상태 폴더와 같은 이유로 여기다 —
    팩 폴더에 두면 build_tts_pack.py 전체 재빌드가 통째로 지우고,
    레포 안에 두면 개인 사진이 git status 에 뜬다."""
    d = state_dir() / "user"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.warning("사용자 폴더 생성 실패(%s): %s", d, e)
    return d


def user_avatar_path() -> Path:
    """확장자를 png 로 고정한다 — 렌더러가 캔버스로 축소해 png 로만 보내오므로
    원본 확장자를 보존할 이유가 없고, 경로가 하나면 '있다/없다' 판정이 단순해진다."""
    return user_dir() / "avatar.png"


def _conversations(db: Path) -> int:
    """이전 대상 후보를 고를 때 쓰는 '내용물 크기' 척도."""
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        finally:
            conn.close()
    except Exception:
        return -1          # 테이블이 없거나 못 열면 후보에서 밀린다


def find_legacy_dbs(hints: Iterable[Path]) -> List[Path]:
    """옛 위치의 DB 후보를 내용이 많은 순서로."""
    seen, out = set(), []
    for h in hints:
        try:
            p = Path(h).resolve()
        except Exception:
            continue
        if not p.is_file() or str(p) in seen:
            continue
        seen.add(str(p))
        out.append(p)
    out.sort(key=lambda p: (_conversations(p), p.stat().st_mtime), reverse=True)
    return out


def migrate_if_needed(hints: Iterable[Path]) -> Optional[Path]:
    """고정 위치에 DB 가 없고 옛 위치에 있으면 **복사**해 온다.

    복사다(이동이 아니다) — 원본을 남겨 두어야 잘못돼도 되돌릴 수 있고, 팩을 떼고 옛 경로로
    돌아가도 그 자리에 기록이 남아 있다. 이미 고정 위치에 DB 가 있으면 아무것도 하지 않는다.

    반환: 실제로 가져온 원본 경로(없으면 None)
    """
    dst = state_db_path()
    try:
        if dst.exists() and dst.stat().st_size > 0:
            return None
    except Exception:
        return None

    for src in find_legacy_dbs(hints):
        if _conversations(src) < 0:
            continue                      # 대화 테이블도 없는 파일은 건너뛴다
        try:
            shutil.copy2(src, dst)
            logger.info("상태 DB 이전: %s → %s", src, dst)
            return src
        except Exception as e:
            logger.warning("상태 DB 이전 실패(%s): %s", src, e)
    return None
