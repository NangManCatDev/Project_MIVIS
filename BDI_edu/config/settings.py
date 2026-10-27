"""
BDI_edu 런타임 설정 모듈.

`.env` 파일을 로드해 앱 전역에서 사용할 설정 객체를 제공한다.
서버 실행 직후(`interface.chat_ui` 최상단)에서 `from config.settings import settings`로 로드된다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

try:
    from dotenv import load_dotenv
except ImportError:  # dotenv 미설치 환경에서도 기본값으로 동작
    def load_dotenv(*_args, **_kwargs):  # type: ignore
        return False


BDI_ROOT = Path(__file__).resolve().parent.parent


def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def _env_str(key: str, default: str) -> str:
    val = os.getenv(key)
    return val if val not in (None, "") else default


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_email_set(key: str) -> frozenset:
    """쉼표로 나눈 이메일 목록 → 소문자 집합(대소문자 무시 비교용)."""
    raw = os.getenv(key) or ""
    return frozenset(p.strip().lower() for p in raw.split(",") if p.strip())


@dataclass
class Settings:
    root_dir: Path = BDI_ROOT
    openai_api_key: str = ""
    gemini_api_key: str = ""

    debug: bool = False
    log_dir: Path = BDI_ROOT / "logs"
    readonly_protect: bool = True

    host: str = "0.0.0.0"
    port: int = 8000

    secret_key: str = "change-me-in-env"

    # 관리자 이메일(소문자). 비어 있으면 이 컴퓨터(127.0.0.1/::1)에서 온 요청만 관리자로 본다.
    # 전역 자원(정답표·교재 분할·시스템 프롬프트·SQL 등)을 가입한 누구나 고칠 수 있었다(감사).
    admin_emails: frozenset = frozenset()

    system_prompt_dir: Path = BDI_ROOT / "system_prompt"
    prompt_history_dir: Path = BDI_ROOT / "system_prompt" / "_history"
    students_db_dir: Path = BDI_ROOT / "students"
    main_db_path: Path = BDI_ROOT / "students.db"

    def ensure_dirs(self) -> None:
        for p in (self.log_dir, self.prompt_history_dir, self.students_db_dir):
            p.mkdir(parents=True, exist_ok=True)


def _load() -> Settings:
    load_dotenv(BDI_ROOT / ".env", override=False)

    s = Settings(
        openai_api_key=_env_str("OPENAI_API_KEY", ""),
        gemini_api_key=_env_str("GEMINI_API_KEY", ""),
        debug=_env_bool("BDI_DEBUG", False),
        log_dir=Path(_env_str("BDI_LOG_DIR", str(BDI_ROOT / "logs"))),
        readonly_protect=_env_bool("BDI_READONLY_PROTECT", True),
        host=_env_str("BDI_HOST", "0.0.0.0"),
        port=_env_int("BDI_PORT", 8000),
        secret_key=_env_str("BDI_SECRET_KEY", "change-me-in-env"),
        admin_emails=_env_email_set("BDI_ADMIN_EMAILS"),
    )
    s.ensure_dirs()
    return s


settings = _load()
