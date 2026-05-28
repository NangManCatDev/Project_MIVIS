"""
main/agent_tools.py — Main Chat AI 에이전트의 '행동 권한' 도구.

보안 설계 원칙 (요구사항):
  1. 능력은 *여기서 register 한 도구만* 존재한다. 미등록 = 능력 부재.
     → 제한은 프롬프트가 아니라 "코드에 함수가 없다"로 강제된다.
  2. 파일은 **읽기 전용** + 단 하나의 허용 루트(AGENT_FS_ROOT = agent_workspace) **하위만**.
     resolve() 후 루트 하위인지 검사해 '..'/심볼릭링크 우회를 막는다. 홈 루트·자격증명
     폴더(.ssh/.aws/.azure/.config 등)는 루트 밖이라 자동 차단된다.
  3. 쓰기/삭제/이동, 셸/subprocess/os.system/eval/exec/importlib 동적실행, 브라우저
     클릭·폼·다운로드·로그인·결제, 캘린더 삭제·공유 등은 **이 파일에 구현하지 않는다.**
     (그런 도구가 없으므로 에이전트는 호출조차 할 수 없다.)

register_agent_tools(llm_client, app) 가 허용된 도구만 등록하고 그 이름 목록을 돌려준다.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

# 에이전트가 읽을 수 있는 단 하나의 허용 루트(화이트리스트). 이 폴더 '하위'만 읽기 가능.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
AGENT_FS_ROOT = (_PROJECT_ROOT / "agent_workspace").resolve()

_MAX_READ_BYTES = 1 * 1024 * 1024   # 단일 파일 읽기 상한 (1MB)
_MAX_LIST = 500                     # 디렉터리당 표시 항목 상한


def _safe_resolve(path: str) -> Optional[Path]:
    """path 를 AGENT_FS_ROOT 기준 절대경로로 해석하고, resolve 후 루트 하위인지 검증.
    루트 밖(상위 탈출/심볼릭링크 타깃 포함)이면 None — 즉 접근 거부."""
    try:
        p = Path(str(path))
        if not p.is_absolute():
            p = AGENT_FS_ROOT / p
        rp = p.resolve()                      # '..' 정규화 + 심볼릭링크 타깃까지 해석
    except Exception:
        return None
    try:
        rp.relative_to(AGENT_FS_ROOT)         # 루트 하위가 아니면 ValueError → 거부
    except ValueError:
        return None
    return rp


def list_directory(path: str = ".") -> str:
    """에이전트 작업 폴더(agent_workspace) 안 디렉터리 목록. 폴더 밖은 접근 불가."""
    rp = _safe_resolve(path)
    if rp is None:
        return "거부됨: 허용된 작업 폴더(agent_workspace) 바깥은 접근할 수 없습니다."
    if not rp.exists():
        return f"경로가 없습니다: {path}"
    if not rp.is_dir():
        return f"디렉터리가 아닙니다: {path}"
    try:
        rows: List[str] = []
        for child in sorted(rp.iterdir(), key=lambda c: (c.is_file(), c.name.lower())):
            if len(rows) >= _MAX_LIST:
                rows.append(f"… (상한 {_MAX_LIST}개 초과 생략)")
                break
            try:
                if child.is_dir():
                    rows.append(f"[DIR]  {child.name}/")
                else:
                    rows.append(f"[FILE] {child.name} ({child.stat().st_size} bytes)")
            except OSError:
                continue
        rel = rp.relative_to(AGENT_FS_ROOT)
        header = f"agent_workspace/{rel}" if str(rel) != "." else "agent_workspace/"
        return header + "\n" + ("\n".join(rows) if rows else "(빈 폴더)")
    except Exception as e:
        return f"오류: {e}"


def read_file(path: str) -> str:
    """에이전트 작업 폴더(agent_workspace) 안 텍스트 파일 읽기(읽기 전용). 폴더 밖은 접근 불가."""
    rp = _safe_resolve(path)
    if rp is None:
        return "거부됨: 허용된 작업 폴더(agent_workspace) 바깥은 접근할 수 없습니다."
    if not rp.exists():
        return f"파일이 없습니다: {path}"
    if not rp.is_file():
        return f"파일이 아닙니다: {path}"
    try:
        size = rp.stat().st_size
        if size > _MAX_READ_BYTES:
            return f"파일이 너무 큽니다 ({size / 1048576:.1f}MB). 1MB 이하만 읽을 수 있습니다."
        return rp.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return f"오류: {e}"


def register_agent_tools(llm_client, app=None) -> List[str]:
    """허용된 에이전트 도구만 LLM 에 등록. 등록된 도구 이름 목록을 반환.

    현재(Phase 1): 파일 읽기 전용(list_directory, read_file) — agent_workspace 하위만.
    (브라우저 열기/이동/읽기는 Phase 2 에서 추가 예정. 쓰기/셸 등은 의도적으로 미구현.)
    """
    try:
        AGENT_FS_ROOT.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.warning("agent_workspace 생성 실패: %s", e)

    llm_client.register_function(
        name="list_directory",
        description=(
            "AI 에이전트 전용 작업 폴더(agent_workspace) 안의 파일/하위폴더 목록을 본다. "
            "이 폴더 바깥(시스템 전체·홈 디렉터리 등)은 접근할 수 없다."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "agent_workspace 기준 상대경로. 루트는 '.' (기본값)."}
            },
            "required": [],
        },
        func=list_directory,
    )
    llm_client.register_function(
        name="read_file",
        description=(
            "AI 에이전트 전용 작업 폴더(agent_workspace) 안의 텍스트 파일 내용을 읽는다(읽기 전용). "
            "이 폴더 바깥은 접근할 수 없고, 파일을 쓰거나 수정/삭제할 수는 없다."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "agent_workspace 기준 상대경로의 텍스트 파일."}
            },
            "required": ["path"],
        },
        func=read_file,
    )

    registered = ["list_directory", "read_file"]
    logger.info("에이전트 도구 등록(읽기 전용, 루트=%s): %s", AGENT_FS_ROOT, registered)
    return registered
