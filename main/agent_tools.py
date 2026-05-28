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
# read_web_page 가 LLM 에게 돌려줄 최대 글자 수(폴백 절단용). 페이지 전문이 토큰 한도(특히
# 16k 모델)를 넘겨 400(context_length_exceeded)이 나는 것을 막는다. 화면 스캔/강조는 전체
# 페이지에서 그대로 일어나고, LLM '텍스트 view'만 앞부분으로 제한된다.
_MAX_READ_WEB_CHARS = 6000
# 이 길이 이상이고 query 가 주어지면 임베딩 RAG(관련 부분만 검색)를 쓴다. 짧으면 그냥 전문.
_MIN_RAG_CHARS = 3000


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

    등록 도구: 파일 읽기(list_directory, read_file — agent_workspace 하위만) + 격리 프로필
    브라우저(open_web_page, navigate_web_page, read_web_page — 보기/읽기 전용).
    (쓰기/삭제/이동·셸·브라우저 클릭/로그인/결제·캘린더 쓰기 등은 의도적으로 미구현 = 능력 부재.)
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

    # ── 브라우저(격리 프로필) — 열기/이동/읽기만. 클릭·폼·다운로드·로그인·결제 도구는 없음 ──
    # 렌더러(agent_browser.js)를 ws_gui 의 _send(단방향)/request(요청-응답)로 제어한다.
    def _gui():
        return getattr(app, "gui", None) if app is not None else None

    _state = {"url": ""}      # 마지막으로 연 URL — RAG 캐시 키로 사용

    def open_web_page(url: str) -> str:
        gui = _gui()
        if gui is None or not hasattr(gui, "_send"):
            return "브라우저 제어를 사용할 수 없습니다(렌더러 미연결)."
        _state["url"] = str(url)
        gui._send("openAgentWebPage", str(url))
        return f"격리 프로필 브라우저 탭에서 열었습니다: {url}  (read_web_page 로 내용을 읽을 수 있음)"

    def navigate_web_page(url: str) -> str:
        gui = _gui()
        if gui is None or not hasattr(gui, "_send"):
            return "브라우저 제어를 사용할 수 없습니다(렌더러 미연결)."
        _state["url"] = str(url)
        gui._send("navigateAgentWebPage", str(url))
        return f"에이전트 브라우저를 이동했습니다: {url}"

    def read_web_page(query: str = "") -> str:
        gui = _gui()
        if gui is None or not hasattr(gui, "request"):
            return "페이지 읽기를 사용할 수 없습니다(렌더러 미연결)."
        text = gui.request("readAgentWebPage", timeout=15.0)
        if not text:
            return "페이지 텍스트를 읽지 못했습니다(아직 안 열렸거나 로딩 중일 수 있음)."
        text = str(text)
        q = (query or "").strip()
        # LLM 이 query 를 빼먹은 경우의 폴백: 사용자 질문을 그대로 임베딩 질의로 쓴다.
        # ('나무위키/요약' 같은 흔한 보조어는 임베딩에서 주제어보다 가중치가 낮아 굳이 키워드
        #  목록으로 떼어내지 않는다 — 그런 방식은 언어·표현마다 깨져 일반화가 안 된다.
        #  핵심 주제만 검색하려면 LLM 이 read_web_page(query=...) 로 직접 주는 게 정석이다.)
        if not q and app is not None:
            q = str(getattr(app, "_current_user_message", "") or "").strip()
        # 질문이 있고 문서가 길면 → 임베딩 RAG 로 '관련 부분만' 추려 반환(토큰 절약·정확도↑).
        if q and len(text) >= _MIN_RAG_CHARS:
            client = getattr(getattr(app, "llm_client", None), "client", None) if app else None
            try:
                from .agent_rag import retrieve
            except Exception:
                retrieve = None
            if retrieve is not None and client is not None:
                picked = retrieve(client, _state.get("url", ""), text, q)
                if picked:
                    return (f"[질문 '{q}' 와 관련된 부분만 페이지 전문에서 검색해 발췌함. "
                            f"인용은 아래 발췌 원문 그대로 사용하세요.]\n\n{picked}")
        # 폴백: 앞부분 절단(질문 없음/짧음/임베딩 불가/실패)
        if len(text) > _MAX_READ_WEB_CHARS:
            text = (text[:_MAX_READ_WEB_CHARS]
                    + "\n\n…(이하 생략: 페이지가 길어 앞부분만 읽었습니다. "
                      "query 를 주면 관련 부분만 추려 더 정확히 읽을 수 있습니다.)")
        return text

    def play_youtube(query: str) -> str:
        """유튜브에서 검색어로 영상을 찾아 격리 브라우저 탭에서 바로 재생한다.
        URL 이동(검색결과 URL → 첫 영상 watch URL)만 쓴다 — 클릭·로그인·결제 없음."""
        gui = _gui()
        if gui is None or not hasattr(gui, "request"):
            return "유튜브 재생을 사용할 수 없습니다(렌더러 미연결)."
        q = str(query or "").strip()
        if not q:
            return "재생할 검색어가 필요합니다."
        res = gui.request("playYoutube", q, timeout=20.0)
        if isinstance(res, dict) and res.get("url"):
            if res.get("title"):
                return f"유튜브에서 '{res['title']}' 영상을 찾아 재생했습니다. ({res['url']})"
            return (f"유튜브 검색 결과를 열었지만 자동 재생할 영상을 특정하지 못했습니다"
                    f"(결과 페이지를 표시함): {res['url']}")
        return "유튜브에서 영상을 찾지 못했습니다."

    def highlight_evidence(items=None) -> str:
        """읽은 페이지에서 '결론의 근거'가 되는 핵심 문장만 화면에서 강조 표시한다(시각 전용).
        화면이 각 문장으로 스크롤되며 중요도별 색으로 강조된다 — 클릭/입력은 일으키지 않는다."""
        gui = _gui()
        if gui is None or not hasattr(gui, "_send"):
            return "강조 표시를 사용할 수 없습니다(렌더러 미연결)."
        if not isinstance(items, list):
            return "items 는 [{quote, importance}] 형식의 배열이어야 합니다."
        norm = []
        for it in items[:12]:                       # 과도한 강조 방지: 최대 12개
            if not isinstance(it, dict):
                continue
            quote = str(it.get("quote") or it.get("text") or "").strip()
            if not quote:
                continue
            imp = str(it.get("importance") or "medium").lower()
            if imp not in ("high", "medium", "low"):
                imp = "medium"
            norm.append({"quote": quote[:600], "importance": imp})
        if not norm:
            return "강조할 문장이 없습니다. quote 는 페이지 원문에서 그대로 인용하세요."
        gui._send("agentHighlight", norm)
        return (f"{len(norm)}개 문장을 화면에서 강조 표시했습니다(중요도별 색). "
                "이 문장들을 근거로 결론을 설명하세요.")

    llm_client.register_function(
        name="open_web_page",
        description=(
            "격리된 브라우저 탭(기존 로그인·쿠키와 분리)에서 웹 페이지를 연다. "
            "보기/읽기 전용 — 클릭·폼 제출·로그인·결제·다운로드는 할 수 없다."
        ),
        parameters={"type": "object",
                    "properties": {"url": {"type": "string", "description": "열 페이지 URL"}},
                    "required": ["url"]},
        func=open_web_page,
    )
    llm_client.register_function(
        name="navigate_web_page",
        description="에이전트 브라우저 탭을 다른 URL 로 이동한다(보기 전용).",
        parameters={"type": "object",
                    "properties": {"url": {"type": "string", "description": "이동할 URL"}},
                    "required": ["url"]},
        func=navigate_web_page,
    )
    llm_client.register_function(
        name="read_web_page",
        description=(
            "에이전트 브라우저 탭에 현재 열린 페이지의 텍스트를 읽는다. "
            "query(이 페이지에서 알아내려는 핵심 질문/주제)를 주면, 페이지 전문을 임베딩 검색해 "
            "질문과 관련된 부분만 추려 반환한다(긴 문서에 권장 — 토큰 절약·정확도↑). "
            "query 가 없으면 앞부분만 반환한다. 인용·강조는 반드시 반환된 발췌 원문 그대로 한다."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "이 페이지에서 알아내려는 핵심 질문/주제(선택). 주면 관련 부분만 추려 읽는다."}
            },
            "required": [],
        },
        func=read_web_page,
    )
    llm_client.register_function(
        name="highlight_evidence",
        description=(
            "read_web_page 로 문서를 읽은 뒤, 결론의 '근거'가 되는 핵심 문장만 화면에서 강조 표시한다. "
            "화면이 각 문장으로 스크롤되며 중요도별 색으로 강조되어 사용자가 근거를 눈으로 따라갈 수 있다. "
            "규칙: (1) quote 는 페이지 원문에서 '그대로' 인용한다(요약·변형 금지 — 안 그러면 화면에서 못 찾는다). "
            "(2) 핵심만 — 결론에 직접 영향을 주는 문장 위주로 소수만(보통 2~6개). 전체/과도한 강조 금지. "
            "(3) importance 로 중요도를 구분: high=결론의 직접 근거, medium=보조, low=참고. "
            "(4) 강조한 문장과 최종 결론은 반드시 연결되어야 한다."
        ),
        parameters={
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "강조할 근거 문장 목록(핵심만, 보통 2~6개).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "quote": {"type": "string",
                                      "description": "페이지 원문에서 그대로 인용한 핵심 문장."},
                            "importance": {"type": "string", "enum": ["high", "medium", "low"],
                                           "description": "결론에 대한 중요도."},
                        },
                        "required": ["quote", "importance"],
                    },
                }
            },
            "required": ["items"],
        },
        func=highlight_evidence,
    )

    llm_client.register_function(
        name="play_youtube",
        description=(
            "유튜브에서 검색어로 영상을 찾아 격리 브라우저 탭에서 바로 재생한다. "
            "사용자가 '유튜브에서 ~ 틀어줘/재생해줘/들려줘/보여줘'라고 하면 이 도구를 쓴다. "
            "검색결과 URL→첫 영상 watch URL 로 이동하는 방식이라 클릭·로그인·결제는 하지 않는다."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "검색해서 재생할 영상(노래·제목·키워드). 유튜브 URL 을 줘도 된다."}
            },
            "required": ["query"],
        },
        func=play_youtube,
    )

    registered = ["list_directory", "read_file",
                  "open_web_page", "navigate_web_page", "read_web_page",
                  "highlight_evidence", "play_youtube"]
    logger.info("에이전트 도구 등록(파일 읽기전용 루트=%s + 격리 브라우저): %s", AGENT_FS_ROOT, registered)
    return registered
