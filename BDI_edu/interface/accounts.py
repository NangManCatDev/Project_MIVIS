"""계정별 저장소 키와 관리자 판정 — 여러 라우트가 함께 쓰는 한 곳.

저장소 키(users.storage_key)
  예전에는 이메일의 '@'·'.' 만 '_' 로 바꿔 파일·폴더 이름으로 썼고, 그 변환이 다섯 군데에 복사돼 있었다.
  그래서 a.b@x.com 과 a_b@x.com 이 같은 students/a_b_x_com.db 와 pdfs/a_b_x_com/ 을 썼고,
  tb_u_alice@x.com 으로 가입하면 PDF 폴더가 alice 의 개인 기출 폴더(pdfs/tb_u_alice_x_com)와 겹쳤으며,
  대소문자만 다른 두 계정이 NTFS 에서 DB 파일 하나를 나눠 썼다(감사).
  이제 경로는 users.storage_key 하나에서만 나온다.
    · 기존 계정: 옛 규칙의 키를 그대로 채운다(backfill) — 데이터가 있는 경로가 한 글자도 안 바뀐다.
    · 새 계정: 이메일을 소문자로 바꾼 뒤 옛 규칙으로 키를 만들되, 다른 계정이 이미 쓰거나 'tb_'(교재 폴더
      예약 접두)로 시작하거나 디스크에 주인 없는 같은 이름의 자료가 있으면 계정 번호를 붙여 유일하게 한다.

관리자
  전역 자원(정답표·교재 분할/연결·공용 교재·시스템 프롬프트·SQL)을 가입한 누구나 고칠 수 있었다(감사).
  BDI_ADMIN_EMAILS 에 든 계정만 관리자다. 그 값이 비어 있으면 이 컴퓨터(루프백)에서 온 요청만 관리자로 본다 —
  MIVIS 는 BDI_edu 를 늘 127.0.0.1 로 띄우므로 로컬 사용은 그대로다.
"""

from __future__ import annotations

import ipaddress
import itertools
import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Optional

from fastapi import HTTPException, Request

from config.settings import settings

logger = logging.getLogger(__name__)

# 교재 네임스페이스(pdfs/tb_shared, pdfs/tb_book, pdfs/tb_u_<키>)가 쓰는 접두 — 사용자 키는 여기로 시작하면 안 된다.
RESERVED_PREFIX = "tb_"
# 새 계정의 키에 남길 글자. 이메일 로컬부는 '/'·'|'·'*'·'?' 도 허용해서(a/b@x.com) 그대로 쓰면 하위 폴더가 되거나
# Windows 에서 만들 수 없는 이름이 됐다.
_UNSAFE_KEY_CHARS = re.compile(r"[^a-z0-9_\-+]")

_key_cache: Dict[str, str] = {}
_key_lock = threading.Lock()
_KEY_CACHE_MAX = 4096


def legacy_storage_key(email: str) -> str:
    """옛 규칙 — 기존 계정의 경로가 이것으로 만들어져 있다. 기존 행 backfill 에만 그대로 쓴다."""
    return (email or "").replace("@", "_").replace(".", "_")


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _pdf_root() -> Path:
    return settings.root_dir / "pdfs"


def _key_on_disk(key: str) -> bool:
    """그 키 이름의 자료가 이미 디스크에 있나(주인 없는 옛 자료를 새 계정이 물려받지 않게)."""
    return ((settings.students_db_dir / f"{key}.db").exists()
            or (_pdf_root() / key).exists()
            or (_pdf_root() / f"{RESERVED_PREFIX}u_{key}").exists())


def _key_taken(conn: sqlite3.Connection, key: str, user_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM users WHERE id <> ? AND lower(storage_key) = lower(?) LIMIT 1", (user_id, key)
    ).fetchone()
    return bool(row) or _key_on_disk(key)


def migrate_storage_keys(conn: sqlite3.Connection) -> int:
    """users.storage_key 열을(없으면) 더하고 비어 있는 행을 옛 규칙의 키로 채운다. 멱등 — 매 기동마다 불러도 된다.

    더하기만 한다: 기존 열·행·파일은 건드리지 않는다. 채운 행 수를 돌려준다."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "storage_key" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN storage_key TEXT")
        logger.info("users.storage_key 열 추가")
    rows = conn.execute(
        "SELECT id, email FROM users WHERE storage_key IS NULL OR storage_key = ''"
    ).fetchall()
    for r in rows:
        conn.execute("UPDATE users SET storage_key = ? WHERE id = ?", (legacy_storage_key(r[1]), r[0]))
    conn.commit()
    if rows:
        logger.info(f"users.storage_key backfill: {len(rows)}행 (옛 규칙 그대로)")
    try:
        # 동시 가입 두 건이 같은 키를 얻지 않게. NTFS 처럼 대소문자를 무시한다.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_storage_key ON users(storage_key COLLATE NOCASE)"
        )
        conn.commit()
    except sqlite3.Error as e:
        # 기존 계정끼리 이미 키가 겹치면(옛 규칙의 충돌) 색인 없이 간다 — 경로는 바꾸지 않는다.
        logger.warning(f"users.storage_key 유일 색인 생성 실패(기존 키 충돌?): {e}")
    return len(rows)


def assign_storage_key(conn: sqlite3.Connection, user_id: int, email: str) -> str:
    """새 계정(이미 INSERT 된 행)의 저장소 키를 정해 기록한다. 커밋은 부른 쪽이 한다."""
    base = _UNSAFE_KEY_CHARS.sub("_", legacy_storage_key(normalize_email(email)).lower()) or "user"

    def candidates():
        if not base.startswith(RESERVED_PREFIX):
            yield base
        for n in itertools.count():
            tail = f"_{n}" if n else ""
            key = f"{base}_u{user_id}{tail}"
            # 접미를 붙여도 'tb_' 로 시작하면 교재 폴더(tb_u_<키>)와 겹칠 수 있다 — 앞에 붙인다.
            yield f"u{user_id}{tail}_{base}" if key.startswith(RESERVED_PREFIX) else key

    for key in candidates():
        if _key_taken(conn, key, user_id):
            continue
        try:
            conn.execute("UPDATE users SET storage_key = ? WHERE id = ?", (key, user_id))
        except sqlite3.IntegrityError:
            continue  # 동시 가입이 방금 같은 키를 가져갔다(유일 색인) — 다음 후보
        with _key_lock:
            _key_cache.pop(email, None)
        return key
    raise RuntimeError("unreachable")  # candidates() 는 끝나지 않는다


def storage_key(email: str) -> str:
    """로그인한 계정 이메일 → 저장소 키. users 에 없으면(이론상 없음) 옛 규칙으로 — 캐시는 하지 않는다."""
    e = (email or "").strip()
    if not e:
        return ""
    with _key_lock:
        hit = _key_cache.get(e)
    if hit:
        return hit
    key: Optional[str] = None
    try:
        conn = sqlite3.connect(str(settings.main_db_path))
        try:
            row = conn.execute("SELECT storage_key FROM users WHERE email = ?", (e,)).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT storage_key FROM users WHERE lower(email) = lower(?) ORDER BY id LIMIT 1", (e,)
                ).fetchone()
            key = row[0] if row and row[0] else None
        finally:
            conn.close()
    except sqlite3.Error as ex:
        logger.warning(f"저장소 키 조회 실패({e}): {ex}")
    if not key:
        return legacy_storage_key(e)
    with _key_lock:
        if len(_key_cache) >= _KEY_CACHE_MAX:
            _key_cache.clear()
        _key_cache[e] = key
    return key


def storage_dir_name(owner: str) -> str:
    """pdfs/ 아래 폴더 이름. 계정 이메일이면 저장소 키, 교재 네임스페이스(tb_shared·tb_book·tb_u_<키>)면 그대로."""
    if "@" in (owner or ""):
        return storage_key(owner)
    return legacy_storage_key(owner)


def student_db_path(email: str) -> Path:
    return settings.students_db_dir / f"{storage_key(email)}.db"


# ---------------------------------------------------------------------------
# 관리자
# ---------------------------------------------------------------------------
ADMIN_DENIED = ("관리자만 할 수 있는 작업입니다. BDI_ADMIN_EMAILS 에 등록된 계정이거나, "
                "그 설정이 없을 때는 이 컴퓨터에서 접속한 경우에만 허용됩니다.")


def _is_loopback(host: str) -> bool:
    try:
        ip = ipaddress.ip_address((host or "").strip("[]"))
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def is_admin(email: Optional[str], client_host: Optional[str]) -> bool:
    admins = settings.admin_emails
    if admins:
        return normalize_email(email or "") in admins
    return _is_loopback(client_host or "")


def require_admin(request: Optional[Request], email: Optional[str]) -> None:
    host = request.client.host if (request is not None and request.client) else ""
    if not is_admin(email, host):
        logger.warning(f"관리자 거부: {email} @ {host or '?'}")
        raise HTTPException(status_code=403, detail=ADMIN_DENIED)
