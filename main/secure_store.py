"""민감한 값(OAuth 토큰 등)을 **평문으로 두지 않고** 저장한다. (설계서 §5.4)

왜 Electron safeStorage 가 아닌가
---------------------------------
설계서는 `safeStorage.encryptString` 을 지목한다. 그런데 토큰을 읽고 쓰는 쪽은 Python 이고
safeStorage 는 Electron(JS) API 다. 매번 IPC 로 왕복시키면 백엔드가 렌더러에 의존하게 되고,
백엔드 단독 실행(pywebview·CLI)에서는 아예 못 쓴다.

safeStorage 가 Windows 에서 실제로 하는 일이 **DPAPI(CryptProtectData)** 이므로, 같은 보호를
Python 에서 직접 부른다. 추가 의존성이 없고(ctypes 만 사용), 보호 수준은 동일하다:
현재 Windows 사용자 계정으로만 복호화된다. 다른 계정·다른 PC 로 파일을 복사해도 못 연다.

한계 — 정직하게
---------------
DPAPI 는 **같은 사용자로 로그인한 프로세스라면 무엇이든** 복호화할 수 있다. 즉 이 PC 에서
이미 사용자 권한으로 도는 악성 코드를 막지는 못한다(safeStorage 도 마찬가지다). 막는 것은
"디스크에 평문으로 남아 백업·동기화·실수로 새어 나가는 것" 이다.

Windows 가 아니면
-----------------
DPAPI 가 없다. 그 경우 **암호화하지 않고 저장하되 그 사실을 로그로 남긴다** — 조용히
평문으로 두면 보호받고 있다고 오해한다.
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform == "win32"
MAGIC = b"MIVIS-DPAPI1\n"        # 헤더로 암호문임을 표시(평문 파일과 구분)


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _take(out: _Blob) -> bytes:
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def available() -> bool:
    """이 플랫폼에서 실제 암호화가 가능한가."""
    return _IS_WIN


def encrypt(data: bytes) -> bytes:
    if not _IS_WIN:
        return data
    out = _Blob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(_blob(data)), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise OSError("CryptProtectData 실패")
    return MAGIC + base64.b64encode(_take(out))


def decrypt(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC):
        return blob                      # 평문(옛 파일) — 그대로 돌려준다
    if not _IS_WIN:
        raise OSError("이 파일은 Windows DPAPI 로 암호화돼 있어 이 플랫폼에서 읽을 수 없습니다")
    raw = base64.b64decode(blob[len(MAGIC):])
    out = _Blob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(_blob(raw)), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise OSError("CryptUnprotectData 실패 — 다른 사용자 계정에서 만든 파일일 수 있습니다")
    return _take(out)


# ── JSON 헬퍼 ────────────────────────────────────────────────────────────────

def write_json(path, obj: Any) -> None:
    """dict 를 암호화해 저장. 디렉터리는 만들고, 쓰기는 원자적으로 한다."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    try:
        blob = encrypt(data)
        if not available():
            logger.warning("이 플랫폼에는 DPAPI 가 없어 %s 를 평문으로 저장합니다", p.name)
    except Exception as e:
        logger.error("암호화 실패 — 평문으로 저장하지 않고 중단합니다: %s", e)
        raise
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, p)                   # 중간에 죽어도 반쪽 파일이 남지 않는다
    try:
        if _IS_WIN:
            os.chmod(p, 0o600)
    except Exception:
        pass


def read_json(path) -> Optional[Any]:
    """저장된 dict. 없거나 읽지 못하면 None."""
    p = Path(path)
    if not p.exists():
        return None
    try:
        return json.loads(decrypt(p.read_bytes()).decode("utf-8"))
    except Exception as e:
        logger.warning("%s 를 읽지 못했습니다: %s", p.name, e)
        return None


def migrate_plaintext(old_path, new_path) -> bool:
    """평문 파일이 있으면 암호화해 옮기고 **원본을 지운다**.

    남겨 두면 암호화한 의미가 없다. 옮긴 사실은 로그로 알린다.
    """
    old, new = Path(old_path), Path(new_path)
    if not old.exists() or new.exists():
        return False
    try:
        obj = json.loads(old.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("평문 토큰을 읽지 못해 이전을 건너뜁니다: %s", e)
        return False
    try:
        write_json(new, obj)
        old.unlink()
        logger.info("평문 토큰을 암호화해 옮겼습니다: %s → %s (원본 삭제)", old.name, new.name)
        return True
    except Exception as e:
        logger.error("토큰 이전 실패(원본은 그대로 둡니다): %s", e)
        return False
