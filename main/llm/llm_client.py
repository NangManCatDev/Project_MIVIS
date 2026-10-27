"""
LLM 클라이언트 모듈
다양한 LLM API와 통신
"""
import contextlib
import logging
import threading
import time
from typing import Optional, Dict, Any, List, Callable, Sequence, Set
import json

logger = logging.getLogger(__name__)


# 도구 결과가 messages 에서 차지할 총 글자 상한, 그리고 눌러 담을 때 남길 앞부분 길이.
_TOOL_CTX_CHARS = 20000
_TOOL_STUB_CHARS = 700


def _is_rate_limit(e: Exception) -> bool:
    """사용량 한도(429/TPM) 인가. SDK 예외 타입에 기대지 않고 문자열도 본다 —
    provider·버전마다 타입이 다르고, 여기서 틀리면 '고장'과 '한도'가 뭉개진다."""
    if getattr(e, "status_code", None) == 429 or e.__class__.__name__ == "RateLimitError":
        return True
    t = str(e).lower()
    return "429" in t or "rate limit" in t or "rate_limit" in t


_QUOTA_MARKS = ("insufficient_quota", "credit_balance_exhausted")


def _is_quota_exhausted(e: Exception) -> bool:
    """크레딧·쿼터 소진인가. OpenAI 는 이것도 **429** 로 준다 — 하지만 기다린다고 풀리지 않는다.
    _is_rate_limit 보다 **먼저** 봐야 한다. 실측(2026-10-27): credit_balance_exhausted 를
    '분당 토큰 한도에 걸렸으니 잠시 뒤 다시' 로 안내해서, 사용자는 기다리면 되는 줄 알았다."""
    if getattr(e, "code", None) in _QUOTA_MARKS or getattr(e, "type", None) in _QUOTA_MARKS:
        return True
    t = str(e)
    return any(m in t for m in _QUOTA_MARKS)


def compact_tool_messages(messages, budget: int = _TOOL_CTX_CHARS) -> int:
    """도구 결과 총량을 상한 아래로 눌러 담는다. **오래된 것부터** 앞부분만 남긴다.

    **왜 필요한가 — 실측 사고.** 도구 루프는 매 라운드 `messages` 를 통째로 다시 보낸다.
    20.7KB 짜리 README 를 한 번 읽으면 그 20.7KB 가 라운드마다 다시 과금된다. 배경
    Agent 까지 같은 키를 쓰면서, gpt-4o TPM 30,000 한도에서 한 요청이 14,032 토큰을
    요구해 429 로 죽었다 — 사용자 화면에는 50초 뒤 "응답 생성에 실패했습니다" 만 떴다.
    (로그: 'Rate limit reached ... Limit 30000, Used 16143, Requested 14032')

    **메시지를 지우지 않고 내용만 줄인다.** assistant(tool_calls) ↔ tool 인접 규약을
    깨면 API 400 이라, 개수와 순서는 반드시 보존해야 한다.

    **불변식(정직하게):** 상한은 *지난* 라운드 결과들의 합에만 적용된다. 가장 최근
    결과는 손대지 않는다 — 방금 부른 도구의 답이 잘리면 그 라운드가 통째로 무의미해진다.
    따라서 이 함수만으로는 전체 크기가 보장되지 않는다. 최신 결과 하나의 크기는
    **도구가 스스로** 묶어야 한다(read_file 12000자 / read_web_page 6000자). 두 층이
    같이 있어야 상한이 성립한다.
    """
    idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    if len(idx) < 2:
        return 0
    older = idx[:-1]
    total = sum(len(messages[i].get("content") or "") for i in older)
    if total <= budget:
        return 0
    trimmed = 0
    for i in older:
        if total <= budget:
            break
        c = messages[i].get("content") or ""
        if len(c) <= _TOOL_STUB_CHARS:
            continue
        stub = c[:_TOOL_STUB_CHARS] + (
            "\n…[앞부분만 남기고 %d자 생략 — 이전 라운드 결과라 접었다. "
            "다시 필요하면 도구를 한 번 더 호출하라]" % (len(c) - _TOOL_STUB_CHARS))
        total -= len(c) - len(stub)
        messages[i]["content"] = stub
        trimmed += 1
    if trimmed:
        logger.info("지난 라운드 도구 결과 %d건을 접어 %d자로 줄임(상한 %d, 최신 결과 제외)",
                    trimmed, total, budget)
    return trimmed


class ToolImage(str):
    """도구 결과에 **화면 이미지**를 함께 싣는다(browser_screenshot).

    str 을 상속한 이유: 도구 결과는 문자열이라는 계약에 호출부가 여럿 기대고 있다(대화 기록·
    타임라인·breadcrumb·도구 결과 압축). 그대로 글로 다뤄지고, 이미지를 볼 수 있는 엔진(claude_code)
    만 image_b64 를 꺼내 이미지 블록으로 보낸다. 못 보는 엔진(OpenAI 경로)에는 tool_result_text 가
    "이미지를 받지 못했다" 를 덧붙인다 — 봤다고 착각해 지어내지 않게.
    """

    def __new__(cls, text: str, image_b64: str, mime: str = "image/jpeg"):
        obj = str.__new__(cls, text)
        obj.image_b64 = image_b64
        obj.mime = mime
        return obj


def tool_result_text(result) -> str:
    """이미지를 못 보는 엔진에 넘길 도구 결과 글."""
    if isinstance(result, ToolImage):
        return (str(result) + "\n(⚠ 이 엔진은 화면 이미지를 받지 못한다 — 이미지를 본 것처럼 말하지 말고 "
                "browser_snapshot 의 번호로 조작하라.)")
    return result


# 이 스레드의 도구 실행을 멈출 조건(BDI 작업 취소·예산 소진). chat_stream 인자를 세 구현에
# 다 늘리지 않으려고 스레드 로컬로 둔다 — 세 제공자 모두 도구를 **호출 스레드에서** 실행한다
# (Claude Code 도 큐로 받아 호출 스레드의 _run_tool 에서 돈다).
_stop_local = threading.local()


# 멈춰서 실행하지 않은 도구의 결과 머리 — 호출부(BDI Agent)가 '실행됨'으로 세지 않게 알아본다.
TOOL_STOPPED_PREFIX = "작업이 멈췄습니다("


@contextlib.contextmanager
def tool_stop_when(reason_fn: Callable[[], Optional[str]]):
    """이 블록 안에서 reason_fn() 이 사유(문자열)를 내면 다음 도구부터 실행하지 않는다."""
    prev = getattr(_stop_local, "fn", None)
    _stop_local.fn = reason_fn
    try:
        yield
    finally:
        _stop_local.fn = prev


class ToolFailure(Exception):
    """도구가 **자기 실패를 스스로 알리는** 수단.

    지금까지 도구는 실패를 알릴 방법이 없었다. 반환값은 문자열 하나뿐이라
    차단 페이지 안내문 482자와 정상 본문이 **똑같이 보였고**, 모델은 매번
    눈치로 판단해야 했다(실측: Google Scholar 차단문을 읽고 조용히 포기).
    타임라인도 그런 턴을 '성공'으로 칠했다.

    이걸 던지면 `_execute_function` 이 `status["ok"]=False` 로 기록하되
    **메시지는 그대로 모델에게 전달한다** — 일반 오류 문구로 덮으면 모델이
    "왜 실패했고 다음에 뭘 해야 하는지" 를 잃는다.
    """

# 대화 기록(conversation_history) 보관 상한. 리스트 자체는 이 개수까지만 적재(메모리 누수 방지).
# 오래된 것부터 버린다. 실제 API 전송 범위는 아래 토큰 예산(_recent_within_budget)이 정한다.
_MAX_HISTORY_MESSAGES = 40

# API 전송용 '최근 대화' 토큰 예산. 과거엔 개수 기준 [-10:] 으로 잘랐는데, 개수는 토큰을
# 무시해 (짧은 잡담 10개=수백토큰 / 파일 인용 10개=수천토큰) 컨텍스트가 들쭉날쭉했다.
# 토큰 예산으로 바꿔, 짧은 대화는 더 많이·긴 대화는 알아서 줄어들게 한다. few-shot 은
# 이 예산과 별개(항상 고정 주입). 길어지는 대화의 '관련 과거 검색'은 추후 벡터 RAG 로(설계만 보류).
_RECENT_TOKEN_BUDGET = 6000


def _approx_tokens(text) -> int:
    """대략적 토큰 수. tiktoken 이 있으면 정확히, 없으면 글자수 기반 근사(영문~4자/토큰,
    한글~1.5자/토큰 혼재를 보수적으로 2자/토큰으로 잡는다)."""
    s = str(text or "")
    try:
        import tiktoken
        # 모델별 인코딩을 매번 찾으면 느리므로 범용 cl100k_base 로 근사(충분히 정확).
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(s))
    except Exception:
        return max(1, len(s) // 2)


# history 에 실제로 쓸 수 있는 예산. system_suffix 가 먹은 만큼 뺀다(ORC-405).
# 바닥을 두는 이유: 의도 블록이 아무리 커도 **직전 대화 몇 마디는 남아야** 한다.
# 예산이 0 이 되면 _recent_within_budget 이 최근 1개만 남겨 대화가 뚝 끊긴다.
_HISTORY_FLOOR = 1500


def _history_budget(reserve_tokens: int = 0) -> int:
    return max(_HISTORY_FLOOR, _RECENT_TOKEN_BUDGET - max(0, int(reserve_tokens or 0)))


def _recent_within_budget(hist: list, budget: int = _RECENT_TOKEN_BUDGET) -> list:
    """history 의 뒤(최근)에서부터 토큰 예산 안에 들어오는 메시지들만 시간순으로 반환.
    개수 기준 [-10:] 을 대체한다. 최소 1개(가장 최근)는 예산을 넘더라도 보장한다."""
    if not hist:
        return []
    picked = []
    used = 0
    for msg in reversed(hist):
        t = _approx_tokens(msg.get("content"))   # 실제(근사) 토큰 — 클램프하지 않는다(예산 우회 방지)
        if picked and used + t > budget:    # 최소 1개는 무조건 포함(picked 비었으면 통과)
            break
        picked.append(msg)
        used += t
    picked.reverse()                        # 다시 시간순
    return picked


# provider 별 '내부 처리용' 기본 모델. config 의 llm.aux_model 로 덮어쓸 수 있다.
# 왜 두 모델인가: 이 앱의 LLM 호출은 성격이 둘로 갈린다.
#   (a) 사용자가 그대로 듣는 말 — 캐릭터 말투가 곧 품질이다. 비싼 모델을 쓴다.
#   (b) JSON 추출·판정·배경 작업 — 결과만 맞으면 되고 말투가 없다. 여기가 토큰을
#       제일 많이 먹는다(BDI 추출은 매 턴, 배경 Agent 는 한 번에 12라운드).
# (b)를 싼 모델로 내리면 비용과 TPM 압박이 같이 내려간다. gpt-4o-mini 입력 단가는
# gpt-4o 의 약 1/17 이다.
DEFAULT_AUX_MODEL = {
    "gpt-4o": "gpt-4o-mini",
    "gpt-4.1": "gpt-4.1-mini",
    "gpt-4-turbo": "gpt-4o-mini",
    "claude-opus-5-5": "claude-haiku-5-5",
    "claude-sonnet-5-5": "claude-haiku-5-5",
    "opus": "haiku",
    "sonnet": "haiku",
}


class LLMClient:
    """LLM 클라이언트 기본 클래스"""

    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-3.5-turbo",
                 aux_model: Optional[str] = None):
        self.api_key = api_key
        self.model = model
        # 내부 처리용 모델. 지정이 없으면 표에서 찾고, 표에도 없으면 본 모델 그대로
        # (모르는 모델에 임의의 'mini' 이름을 지어내면 400 이 난다).
        self.aux_model = aux_model or DEFAULT_AUX_MODEL.get(model, model)
        self.conversation_history: List[Dict[str, str]] = []
        # 고정 few-shot 예시. 캐릭터의 examples.json 에서 로드한 user/assistant 쌍을
        # system 다음·실제 대화 history 앞에 항상 끼워넣어 첫 응답부터 말투를 고정한다.
        # conversation_history 와 분리해 둬서 [-10:] 트림에 밀려나지 않는다.
        self.few_shot: List[Dict[str, str]] = []
        self.system_prompt = """당신은 MIVIS입니다. 아이언맨의 AI 어시스턴트처럼 행동하세요.
친절하고 전문적이며, 때로는 유머러스하게 대답하세요.
한국어로 대화하세요."""
        self.functions: Dict[str, Callable] = {}
        self.function_definitions: List[Dict[str, Any]] = []
        # 도구 메타(그룹·승인필요)는 **정의 dict 와 분리해 여기 둔다**.
        # function_definitions 의 dict 는 OpenAI 경로에서 가공 없이 그대로 와이어에 실린다
        # (FunctionDefinition 은 TypedDict 라 런타임 검증이 없어 여분 키가 그냥 전송된다).
        # 메타를 정의에 인라인하면 ① provider 별 payload 가 비대칭이 되고
        # ② 그룹 배정을 바꾸기만 해도 tools= 해시가 흔들린다.
        self.function_meta: Dict[str, Dict[str, Any]] = {}
        # 이 클라이언트가 실제로 낸 API 호출 누적 수(ORC-R1-d 3중 계측의 콜 수 축).
        # ⚠ 인스턴스 전역 카운터라 **동시 턴에서는 델타가 섞인다**. Phase 0 은 기록만
        #   하고, 정확한 턴별 계수가 필요해지면 호출 스코프 카운터로 승격한다.
        self.api_calls = 0
        # 마지막 실패의 종류: None | "rate_limit" | "quota" | "auth" | "error".
        # 호출부가 사용자에게 **왜** 실패했는지 말할 수 있게 한다(429 는 고장이 아니다).
        self.last_error: Optional[str] = None
        # 사용자에게 그대로 보일 실패 사유(있으면 app 이 last_error 보다 먼저 쓴다).
        self.last_error_message: Optional[str] = None

    def initialize(self) -> bool:
        """LLM 클라이언트 초기화"""
        raise NotImplementedError("하위 클래스에서 구현해야 합니다.")
    
    def chat(self, message: str) -> Optional[str]:
        """LLM과 대화 (비스트리밍).

        ⚠ **이 경로에는 스코핑도 승인 게이트도 없다.** 도구 전체가 노출되고 전체가
        실행 가능하며 `requires_approval` 도 검사하지 않는다. 노출과 실행이 일치하므로
        누수는 아니지만, **Agent 실행에 쓰면 ORC-207/508 이 통째로 우회된다.**
        Agent 는 반드시 `chat_stream(tool_groups=…, background=True)` 을 쓴다.
        """
        raise NotImplementedError("하위 클래스에서 구현해야 합니다.")
    
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None,
                    history: Optional[list] = None,
                    tool_groups: Optional[Sequence[str]] = None,
                    tool_exclude: Optional[Sequence[str]] = None,
                    on_tool_call: Optional[Callable[..., None]] = None,
                    on_tool_start: Optional[Callable[[str, dict], None]] = None,
                    background: bool = False,
                    system_override: Optional[str] = None,
                    reserve_tokens: int = 0,
                    max_rounds: Optional[int] = None,
                    max_output_tokens: Optional[int] = None,
                    model: Optional[str] = None) -> Optional[str]:
        """스트리밍 모드로 LLM과 대화

        system_suffix: 이번 호출에 한해 시스템 프롬프트 뒤에 덧붙일 지시문
            (예: '일본어 발음' 모드의 한국어/일본어 동시 출력 형식). 저장된
            self.system_prompt 는 바꾸지 않는다.
        history: 이 세션의 대화 기록 리스트(멀티세션). None 이면 전역 history 사용.
        tool_groups: 이번 호출에 노출·실행을 허용할 도구 그룹. None 이면 전체.
        tool_exclude: 그 뒤에 빼는 그룹. 화이트리스트로는 'A 빼고 전부'를 쓸 수 없다.
        reserve_tokens: system_suffix 가 이미 먹은 토큰. history 예산에서 뺀다(ORC-405).
        on_tool_call: 도구 실행 **후** (name, args, result, elapsed_ms, ok) 로 불린다.
        on_tool_start: 도구 실행 **직전** (name, args) 로 불린다. 45~81초짜리 턴에서
            사용자가 볼 수 있는 유일한 '지금 무엇을 하는 중' 신호다.
        background: True 면 requires_approval 도구를 실행하지 않는다.
        max_rounds / max_output_tokens: 도구 라운드 상한(기본 6)과 출력 토큰 상한(기본 500).
            **대화 기본값을 백그라운드 조사에 그대로 쓰면 안 된다.** 자료 조사는
            검색 1 + 페이지 N 회를 쓰므로 6라운드면 논문 2~3편에서 예산이 끝나고,
            500토큰이면 제목·URL·요약을 나열하다 잘린다. 실측에서 사용자가 받은
            "구체적인 논문 제목과 링크를 원하시면 추가로 검색하여..." 가 그 증상이었다.
            대화 경로는 첫 토큰 지연(ORC-R2) 때문에 기본값을 유지한다.

        ⚠ 아래 셋은 전부 기본값이 있어 기존 호출부를 수정 없이 동작시킨다.
        """
        raise NotImplementedError("하위 클래스에서 구현해야 합니다.")

    def _effective_system_prompt(self, system_suffix: Optional[str] = None,
                                 system_override: Optional[str] = None) -> str:
        """이번 호출용 시스템 프롬프트 (기본 + 선택적 suffix, 또는 완전 교체).

        `system_override` 는 캐릭터 프롬프트를 **통째로 대체**한다. 백그라운드 Agent 가
        쓴다 — suffix 로 덧붙이면 2497자짜리 캐릭터 페르소나가 작업 지시를 압도해서,
        Agent 가 일을 하는 대신 **캐릭터로서 잡담한다.**
        실측: "논문 찾기" 작업의 결과물이 *"조금만 기다려 주세요.[emotion:calm]"* 였다 —
        감정 태그까지 붙은 걸 보면 그건 작업 결과가 아니라 대사다.
        """
        if system_override:
            return system_override
        if system_suffix:
            return f"{self.system_prompt}{system_suffix}"
        return self.system_prompt
    
    def complete(self, system_prompt: str, user_content: str,
                 max_tokens: int = 300, temperature: float = 0.8,
                 model: Optional[str] = None) -> str:
        """대화 기록·도구 없이 1회성 보조 생성(예: 음성 에이전트).
        기본 구현은 미지원('') — 제공자별 클라이언트에서 오버라이드한다."""
        return ""

    def complete_stream(self, system_prompt: str, user_content: str,
                        on_chunk=None, max_tokens: int = 300, temperature: float = 0.8,
                        model: Optional[str] = None) -> str:
        """1회성 스트리밍 보조 생성. on_chunk(델타) 를 호출하며 전체 텍스트를 반환.
        기본 구현은 비스트리밍 complete() 로 폴백(델타 한 번)."""
        text = self.complete(system_prompt, user_content,
                             max_tokens=max_tokens, temperature=temperature, model=model)
        if text and on_chunk:
            try:
                on_chunk(text)
            except Exception:
                pass
        return text

    def reset_conversation(self):
        """대화 기록 초기화"""
        self.conversation_history = []

    def _remember(self, role: str, content):
        """대화 기록에 추가하고 상한(_MAX_HISTORY_MESSAGES)을 넘으면 오래된 것부터 버린다."""
        self._remember_into(self.conversation_history, role, content)

    @staticmethod
    def _remember_into(hist: list, role: str, content):
        """지정한 history 리스트에 추가 + 상한 트림(멀티세션: 세션별 history 에 직접 기록).
        세션 history 를 인자로 받으면 self.conversation_history(전역)를 건드리지 않아 동시성 안전."""
        hist.append({"role": role, "content": content})
        overflow = len(hist) - _MAX_HISTORY_MESSAGES
        if overflow > 0:
            del hist[:overflow]
    
    def add_system_message(self, message: str):
        """시스템 메시지 추가"""
        self.system_prompt = message
    
    def register_function(self, name: str, description: str, parameters: Dict[str, Any],
                         func: Callable, *, group: str = "core",
                         requires_approval: bool = False, side_effect: bool = False):
        """
        함수 등록 (Function Calling)

        Args:
            name: 함수 이름
            description: 함수 설명
            parameters: 함수 파라미터 스키마 (JSON Schema 형식)
            func: 실제 함수
            group: 도구 그룹. Agent 에게 노출 범위를 좁힐 때 쓴다(_defs_for).
            requires_approval: 쓰기·전송·삭제 등 사람 확인이 필요한 동작인가.
                               백그라운드 실행에서 이런 도구는 실행하지 않는다.
            side_effect: 승인 카드는 없지만 **세상을 바꾸는** 동작인가(예약 취소·설정 쓰기·화면 조작·
                         재생·의도 조작). 사람이 대화로 시키면 그냥 하지만, 사람이 없는 백그라운드
                         (예약 작업·BDI 작업)에서는 승인 필요 도구처럼 실행하지 않는다 — 읽은 페이지의
                         문장이 이런 도구를 부르게 만드는 길을 막는다.

        ⚠ **같은 이름을 다시 등록하면 덮어쓴다(append 하지 않는다).**
           예전에는 functions(dict)만 덮어쓰고 function_definitions(list)에는 append 해서,
           설정 저장 한 번에 캘린더 5 + 교통 1 이 2벌이 되어 tools= 배열에 중복 이름이
           실렸다. 정의가 중복되면 tools= 해시가 흔들려 계측이 성립하지 않는다.
        """
        self.functions[name] = func
        self.function_meta[name] = {"group": group, "requires_approval": requires_approval,
                                    "side_effect": side_effect}
        entry = {"name": name, "description": description, "parameters": parameters}
        for i, d in enumerate(self.function_definitions):
            if d.get("name") == name:
                self.function_definitions[i] = entry
                logger.debug("함수 재등록(덮어씀): %s", name)
                break
        else:
            self.function_definitions.append(entry)
            logger.info(f"함수 등록: {name}")

    def _defs_for(self, allowed_groups: Optional[Sequence[str]] = None,
                  exclude_groups: Optional[Sequence[str]] = None
                  ) -> Optional[List[Dict[str, Any]]]:
        """이번 호출에 노출할 도구 정의 목록.

        allowed_groups 가 None 이면 전체(현행 동작). 아니면 그 그룹의 도구만 남긴다.
        exclude_groups 는 그 뒤에 적용되는 **빼기**다.
        반환은 **{name, description, parameters} 3키 dict** 뿐이다 — 메타는 싣지 않는다.
        노출할 것이 없으면 [] 가 아니라 **None** 을 돌려준다(빈 tools= 배열은 API 가 거부).

        **왜 빼기가 따로 필요한가.** ORC-202 는 "의도 도구 넷을 active 가 있을 때만
        노출" 을 요구하는데, 화이트리스트로 그것을 쓰려면 *나머지 전 그룹을 열거*해야
        한다. 그러면 나중에 누가 새 그룹의 도구를 등록했을 때 **일반 대화 턴에서
        조용히 사라진다** — ORC-208 이 경고한 바로 그 실패("노출되지 않은 도구는
        존재하지 않는 것과 같다")를 우리 손으로 만드는 셈이다. 빼기는 그럴 수 없다.
        """
        if not self.function_definitions:
            return None
        if allowed_groups is None:
            defs = list(self.function_definitions)
        else:
            allow = set(allowed_groups)
            defs = [d for d in self.function_definitions
                    if self.function_meta.get(d["name"], {}).get("group", "core") in allow]
        if exclude_groups:
            deny = set(exclude_groups)
            defs = [d for d in defs
                    if self.function_meta.get(d["name"], {}).get("group", "core") not in deny]
        return defs or None

    def _allowed_names(self, allowed_groups: Optional[Sequence[str]] = None,
                       exclude_groups: Optional[Sequence[str]] = None) -> Optional[Set[str]]:
        """이번 호출에 '실행까지' 허용되는 도구 이름. None = 제한 없음."""
        if allowed_groups is None and not exclude_groups:
            return None
        defs = self._defs_for(allowed_groups, exclude_groups) or []
        return {d["name"] for d in defs}

    def requires_approval(self, name: str) -> bool:
        """이 도구가 사람 확인을 요구하는가 (ORC-507).

        문자열 매칭 대신 이것을 쓴다 — `_execute_function` 의 거부 문구를 파싱하면
        문구를 다듬는 순간 승인 경로가 조용히 깨진다.
        """
        return bool(self.function_meta.get(name, {}).get("requires_approval"))

    def tools_in_group(self, group: str) -> Set[str]:
        """그룹에 속한 도구 이름 (function_meta 의 역색인). 예측 정확도 계산에 쓴다."""
        return {n for n, m in self.function_meta.items() if m.get("group", "core") == group}

    def _execute_function(self, function_name: str, arguments: Dict[str, Any],
                          *, allowed: Optional[Set[str]] = None,
                          background: bool = False,
                          status: Optional[Dict[str, Any]] = None) -> str:
        """함수 실행.

        allowed 가 주어지면 그 목록 밖의 도구는 **실행하지 않는다**. tools= 를 좁히는 것은
        '노출'만 좁힐 뿐이라, 이 검사가 없으면 계층 경계가 그림에만 존재한다.
        background=True 면 requires_approval 도구를 실행하지 않는다(사람 확인 필요).

        ⚠ allowed/background 는 절대 self 에 보관하지 않는다 — 동시 턴·동시 run 이
          같은 클라이언트 인스턴스를 공유하므로 경합한다.

        `status` 는 호출자가 준 **빈 dict** 다. 여기에 {"ok":bool,"reason":str} 을 채운다.
        왜 반환값이 아니라 out 파라미터인가 — 이 함수는 실패도 **정상 문자열**로 돌려주고
        (모델이 읽고 스스로 교정하게), 호출부 4곳이 그 계약에 기대고 있다. 반환 타입을
        바꾸면 넷을 다 고쳐야 한다. 그리고 **문자열을 파싱해 성패를 재구성하면 안 된다** —
        문구를 다듬는 순간 조용히 깨진다(ORC-507-a 와 같은 이유).
        self 에 담지 않는 것도 같은 이유다: 동시 턴이 서로의 상태를 덮어쓴다.
        """
        def _fail(reason: str, msg: str) -> str:
            if status is not None:
                status["ok"], status["reason"] = False, reason
            return msg

        if status is not None:
            status["ok"], status["reason"] = True, ""

        # 작업이 취소됐거나 예산이 다 됐으면 더 실행하지 않는다 — 예전엔 취소·예산을 LLM 호출
        # 앞뒤에서만 봐서, 한 번의 호출(최대 12라운드) 동안 몇 분씩 웹을 더 돌았다(감사).
        _stop_fn = getattr(_stop_local, "fn", None)
        if _stop_fn is not None:
            try:
                _why = _stop_fn()
            except Exception:
                _why = None
            if _why:
                return _fail("stopped", f"{TOOL_STOPPED_PREFIX}{_why}). 도구를 더 부르지 말고 "
                                        "지금까지 확인한 것만 짧게 적고 끝내세요.")

        if function_name not in self.functions:
            return _fail("unknown", f"함수 '{function_name}'를 찾을 수 없습니다.")
        if allowed is not None and function_name not in allowed:
            logger.warning("허용되지 않은 도구 호출 차단: %s", function_name)
            return _fail("not_allowed",
                         f"'{function_name}' 은(는) 이번 작업에서 사용할 수 없는 도구입니다.")
        if background and self.function_meta.get(function_name, {}).get("requires_approval"):
            logger.info("승인 필요 도구는 백그라운드에서 실행하지 않음: %s", function_name)
            return _fail("needs_approval",
                         f"'{function_name}' 은(는) 사용자 확인이 필요한 동작이라 "
                         f"백그라운드에서 실행하지 않았습니다. 사용자에게 물어보세요.")
        if background and self.function_meta.get(function_name, {}).get("side_effect"):
            logger.info("부작용 도구는 백그라운드에서 실행하지 않음: %s", function_name)
            return _fail("background_side_effect",
                         f"'{function_name}' 은(는) 화면·설정·예약을 바꾸는 동작이라 사람이 없는 "
                         f"백그라운드 작업에서는 하지 않습니다. 결과에 '사용자가 직접 할 일'로 적으세요.")

        try:
            result = self.functions[function_name](**arguments)
            if isinstance(result, str):
                return result
            else:
                return json.dumps(result, ensure_ascii=False)
        except ToolFailure as e:
            # 도구가 스스로 실패라고 말한 경우 — 메시지는 **그대로** 넘긴다.
            logger.info("도구 실패 신고 (%s): %s", function_name, e)
            return _fail("tool_failure", str(e))
        except Exception as e:
            logger.error(f"함수 실행 오류 ({function_name}): {e}")
            return _fail("exception", f"함수 실행 중 오류가 발생했습니다: {str(e)}")


class OpenAILLMClient(LLMClient):
    """OpenAI API 클라이언트"""
    
    def initialize(self) -> bool:
        """OpenAI 클라이언트 초기화"""
        try:
            from openai import OpenAI
            if not self.api_key:
                logger.error("OpenAI API 키가 설정되지 않았습니다.")
                return False
            
            self.client = OpenAI(api_key=self.api_key)
            logger.info("OpenAI 클라이언트 초기화 완료")
            return True
        except ImportError:
            logger.error("openai 라이브러리가 설치되지 않았습니다.")
            logger.error("pip install openai")
            return False
        except Exception as e:
            logger.error(f"OpenAI 클라이언트 초기화 실패: {e}")
            return False
    
    def complete(self, system_prompt: str, user_content: str,
                 max_tokens: int = 300, temperature: float = 0.8,
                 model: Optional[str] = None) -> str:
        """대화 기록·도구 없이 1회성 호출(음성 에이전트 등 보조 생성용)."""
        try:
            self.api_calls += 1        # ORC-R1-d 콜 수 계측
            resp = self.client.chat.completions.create(
                model=model or self.model,
                messages=[{"role": "system", "content": system_prompt},
                          {"role": "user", "content": user_content}],
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return (resp.choices[0].message.content or "").strip()
        except Exception as e:
            logger.error(f"complete 오류: {e}")
            return ""

    def complete_stream(self, system_prompt: str, user_content: str,
                        on_chunk=None, max_tokens: int = 300, temperature: float = 0.8,
                        model: Optional[str] = None) -> str:
        """1회성 스트리밍 호출 — 델타를 on_chunk 로 흘리며 전체 텍스트 반환(음성 에이전트 조기 발화용)."""
        try:
            self.api_calls += 1        # ORC-R1-d 콜 수 계측
            stream = self.client.chat.completions.create(
                model=model or self.model,
                messages=[{"role": "system", "content": system_prompt},
                          {"role": "user", "content": user_content}],
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
            )
            full = ""
            for chunk in stream:
                delta = chunk.choices[0].delta
                if delta and delta.content:
                    full += delta.content
                    if on_chunk:
                        on_chunk(delta.content)
            return full.strip()
        except Exception as e:
            logger.error(f"complete_stream 오류: {e}")
            return ""

    def chat(self, message: str) -> Optional[str]:
        """OpenAI와 대화"""
        try:
            # 대화 기록에 사용자 메시지 추가
            self._remember("user", message)
            
            # API 호출
            messages = [{"role": "system", "content": self.system_prompt}]
            messages.extend(self.few_shot)                     # 고정 few-shot(말투 샘플)
            messages.extend(_recent_within_budget(self.conversation_history))  # 토큰 예산 내 최근 대화

            # Function Calling 지원
            tools = None
            _defs = self._defs_for(None)
            if _defs:
                tools = [{"type": "function", "function": func_def} for func_def in _defs]

            self.api_calls += 1        # ORC-R1-d 콜 수 계측
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.7,
                max_tokens=500,
                tools=tools,
                tool_choice="auto" if tools else None
            )
            
            response_message = response.choices[0].message
            assistant_message = response_message.content
            
            # Function Calling 처리
            if response_message.tool_calls:
                messages.append(response_message)
                for tool_call in response_message.tool_calls:
                    function_name = tool_call.function.name
                    function_args = json.loads(tool_call.function.arguments)
                    function_result = self._execute_function(function_name, function_args)
                    
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": function_name,
                        "content": function_result
                    })
                
                # 함수 실행 결과를 포함하여 다시 호출
                self.api_calls += 1        # ORC-R1-d 콜 수 계측
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=0.7,
                    max_tokens=500
                )
                assistant_message = response.choices[0].message.content
            
            self._remember("assistant", assistant_message)
            
            logger.info(f"LLM 응답: {assistant_message}")
            return assistant_message
            
        except Exception as e:
            logger.error(f"LLM 통신 오류: {e}")
            return None
    
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None,
                    history: Optional[list] = None,
                    tool_groups: Optional[Sequence[str]] = None,
                    tool_exclude: Optional[Sequence[str]] = None,
                    on_tool_call: Optional[Callable[..., None]] = None,
                    on_tool_start: Optional[Callable[[str, dict], None]] = None,
                    background: bool = False,
                    system_override: Optional[str] = None,
                    reserve_tokens: int = 0,
                    max_rounds: Optional[int] = None,
                    max_output_tokens: Optional[int] = None,
                    model: Optional[str] = None) -> Optional[str]:
        """스트리밍 모드로 OpenAI와 대화.
        history 가 주어지면 그 세션 history 리스트에 기록·참조(멀티세션 격리, 동시성 안전).
        없으면 전역 self.conversation_history 사용(하위호환).

        tool_groups: 이번 호출에 노출·실행을 허용할 도구 그룹. None 이면 전체(현행).
        on_tool_call: 도구가 실행될 때마다 (name, args, result, elapsed_ms) 로 호출.
            elapsed_ms 는 그 도구 **한 번의** 실행 시간이다(턴 누적이 아니다).
        background: True 면 requires_approval 도구를 실행하지 않는다.

        ⚠ tool_groups/background 는 self 에 저장하지 않는다 — 같은 인스턴스를
          동시 턴·동시 run 이 공유하므로 경합한다. 호출마다 지역 변수로 흐른다.
        """
        hist = history if history is not None else self.conversation_history
        allowed = self._allowed_names(tool_groups, tool_exclude)
        # 지난 실패 사유를 지운다 — 남겨 두면 크레딧을 채운 뒤의 빈 응답에도 '크레딧이 다 떨어져'가 떴다.
        self.last_error = self.last_error_message = None
        try:
            # 대화 기록에 사용자 메시지 추가(해당 세션)
            self._remember_into(hist, "user", message)

            # API 호출
            messages = [{"role": "system",
                        "content": self._effective_system_prompt(system_suffix, system_override)}]
            messages.extend(self.few_shot)                     # 고정 few-shot(말투 샘플)
            # ORC-405 — 활성 의도 블록이 먹은 만큼 history 예산을 줄인다.
            # 빼지 않으면 장기 의도가 조용히 컨텍스트 한계를 넘긴다.
            messages.extend(_recent_within_budget(hist, _history_budget(reserve_tokens)))

            # Function Calling 지원 — 이번 호출에 노출할 것만 (None = 전체)
            tools = None
            _defs = self._defs_for(tool_groups, tool_exclude)
            if _defs:
                tools = [{"type": "function", "function": func_def} for func_def in _defs]

            # ── 멀티스텝 도구 호출 루프 ──
            # 도구를 호출하면 결과를 넣어 LLM 을 다시 부르고, 더 부를 도구가 없을 때(최종 텍스트)
            # 까지 반복한다. 매 라운드 tools 를 넘겨야 open_web_page 다음에 read_web_page 후
            # 요약 같은 다단계 행동이 가능하다. (무한루프 방지 — 최대 _MAX_TOOL_ROUNDS 회)
            _MAX_TOOL_ROUNDS = int(max_rounds or 6)
            _OUT_TOKENS = int(max_output_tokens or 500)
            final_text = ""
            for _round in range(_MAX_TOOL_ROUNDS):
                # 매 라운드 재전송되는 도구 결과를 상한 안으로 눌러 담는다(429 방지).
                compact_tool_messages(messages)
                self.api_calls += 1        # ORC-R1-d 콜 수 계측
                stream = self.client.chat.completions.create(
                    model=model or self.model,
                    messages=messages,
                    temperature=0.7,
                    max_tokens=_OUT_TOKENS,
                    stream=True,
                    tools=tools,
                    tool_choice="auto" if tools else None,
                )

                text_this = ""
                tool_calls = []
                for chunk in stream:
                    delta = chunk.choices[0].delta
                    if delta.content:
                        text_this += delta.content
                        if on_chunk:
                            on_chunk(delta.content)
                    if delta.tool_calls:
                        for tcd in delta.tool_calls:
                            if tcd.index is None:
                                continue
                            while tcd.index >= len(tool_calls):
                                tool_calls.append({"id": "", "type": "function",
                                                   "function": {"name": "", "arguments": ""}})
                            cur = tool_calls[tcd.index]
                            if tcd.id:
                                cur["id"] = tcd.id
                            if tcd.function:
                                if tcd.function.name:
                                    cur["function"]["name"] = tcd.function.name
                                if tcd.function.arguments:
                                    cur["function"]["arguments"] += tcd.function.arguments

                if not tool_calls:
                    final_text = text_this          # 더 부를 도구 없음 = 최종 답변
                    break

                # 도구 호출 → 실행하고 결과를 넣어 다음 라운드로 (도구 호출 중간 텍스트도 스트리밍됨)
                messages.append({"role": "assistant",
                                 "content": text_this if text_this else None,
                                 "tool_calls": tool_calls})
                for tc in tool_calls:
                    function_name = tc["function"]["name"]
                    try:
                        function_args = json.loads(tc["function"]["arguments"] or "{}")
                    except Exception:
                        function_args = {}
                    if on_tool_start:
                        # 훅 실패가 대화를 죽이면 안 된다(ORC-R5).
                        try:
                            on_tool_start(function_name, function_args)
                        except Exception as _e:
                            logger.debug("on_tool_start 훅 오류(무시): %s", _e)
                    _t0 = time.monotonic()
                    _st = {}
                    function_result = self._execute_function(
                        function_name, function_args,
                        allowed=allowed, background=background, status=_st)
                    _elapsed_ms = int((time.monotonic() - _t0) * 1000)
                    if on_tool_call:
                        try:
                            on_tool_call(function_name, function_args, function_result,
                                         _elapsed_ms, _st.get("ok", True))
                        except Exception as _e:
                            logger.debug("on_tool_call 훅 오류(무시): %s", _e)
                    messages.append({"role": "tool", "tool_call_id": tc["id"],
                                     "name": function_name, "content": tool_result_text(function_result)})
            else:
                # 최대 라운드 도달. 마지막 라운드까지 도구만 부르고 텍스트가 없으면, 도구 없이
                # 한 번 더 호출해 '최종 답변'을 강제로 받아낸다(빈 응답='실패' 방지).
                final_text = text_this
                if not final_text.strip():
                    try:
                        compact_tool_messages(messages)
                        self.api_calls += 1        # ORC-R1-d 콜 수 계측
                        stream2 = self.client.chat.completions.create(
                            model=model or self.model,
                            messages=messages,
                            temperature=0.7,
                            max_tokens=_OUT_TOKENS,
                            stream=True,
                        )
                        for chunk in stream2:
                            d = chunk.choices[0].delta
                            if d.content:
                                final_text += d.content
                                if on_chunk:
                                    on_chunk(d.content)
                    except Exception as e:
                        logger.warning("최종 답변 강제 호출 실패: %s", e)

            # 대화 기록에 추가(해당 세션)
            self._remember_into(hist, "assistant", final_text)

            logger.info(f"LLM 스트리밍 응답 완료: {final_text[:50]}...")
            return final_text

        except Exception as e:
            # 429(TPM 초과)는 '고장'이 아니라 '한도'다. 같은 문구로 뭉뚱그리면 사용자도
            # 나중의 나도 원인을 못 찾는다 — 실제로 50초를 기다린 끝에 나온 게
            # "응답 생성에 실패했습니다" 한 줄이었다.
            if _is_quota_exhausted(e):
                self.last_error = "quota"
                self.last_error_message = (
                    "OpenAI 크레딧이 다 떨어져 답을 만들지 못했습니다. 기다려도 풀리지 않습니다 — "
                    "platform.openai.com 에서 충전하거나, 설정 → LLM 제공자를 "
                    "claude_code(구독 로그인)로 바꿔 주세요.")
            else:
                self.last_error = "rate_limit" if _is_rate_limit(e) else "error"
                self.last_error_message = None
            logger.error("LLM 스트리밍 통신 오류%s: %s",
                         {"rate_limit": " (사용량 한도)", "quota": " (크레딧 소진)"}
                         .get(self.last_error, ""), e)
            return None


class AnthropicLLMClient(LLMClient):
    """Anthropic (Claude) API 클라이언트"""
    
    def initialize(self) -> bool:
        """Anthropic 클라이언트 초기화"""
        try:
            import anthropic
            if not self.api_key:
                logger.error("Anthropic API 키가 설정되지 않았습니다.")
                return False
            
            self.client = anthropic.Anthropic(api_key=self.api_key)
            logger.info("Anthropic 클라이언트 초기화 완료")
            return True
        except ImportError:
            logger.error("anthropic 라이브러리가 설치되지 않았습니다.")
            logger.error("pip install anthropic")
            return False
        except Exception as e:
            logger.error(f"Anthropic 클라이언트 초기화 실패: {e}")
            return False
    
    def chat(self, message: str) -> Optional[str]:
        """Anthropic과 대화"""
        try:
            # 대화 기록에 사용자 메시지 추가
            self._remember("user", message)
            
            # 메시지 포맷 변환 (고정 few-shot 을 실제 대화 앞에 둔다)
            messages = list(self.few_shot)
            for msg in _recent_within_budget(self.conversation_history):  # 토큰 예산 내 최근 대화
                messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })

            # Function Calling 지원 (tools) — 이번 호출에 노출할 것만
            tools = None
            _defs = self._defs_for(None)
            if _defs:
                tools = [{"name": d["name"], "description": d["description"],
                          "input_schema": d["parameters"]} for d in _defs]

            self.api_calls += 1        # ORC-R1-d 콜 수 계측
            response = self.client.messages.create(
                model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                max_tokens=500,
                system=self.system_prompt,
                messages=messages,
                tools=tools
            )
            
            # Function Calling 처리
            if response.stop_reason == "tool_use":
                # 도구 사용이 필요한 경우
                tool_uses = [block for block in response.content if block.type == "tool_use"]
                messages.append({
                    "role": "assistant",
                    "content": response.content
                })
                
                for tool_use in tool_uses:
                    function_name = tool_use.name
                    function_args = tool_use.input
                    function_result = self._execute_function(function_name, function_args)
                    
                    messages.append({
                        "role": "user",
                        "content": [{
                            "type": "tool_result",
                            "tool_use_id": tool_use.id,
                            "content": function_result
                        }]
                    })
                
                # 함수 실행 결과를 포함하여 다시 호출
                self.api_calls += 1        # ORC-R1-d 콜 수 계측
                response = self.client.messages.create(
                    model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                    max_tokens=500,
                    system=self.system_prompt,
                    messages=messages,
                    tools=tools
                )
            
            assistant_message = response.content[0].text if response.content else ""
            self._remember("assistant", assistant_message)
            
            logger.info(f"LLM 응답: {assistant_message}")
            return assistant_message
            
        except Exception as e:
            logger.error(f"LLM 통신 오류: {e}")
            return None
    
    def chat_stream(self, message: str, on_chunk: Optional[Callable[[str], None]] = None,
                    system_suffix: Optional[str] = None,
                    history: Optional[list] = None,
                    tool_groups: Optional[Sequence[str]] = None,
                    tool_exclude: Optional[Sequence[str]] = None,
                    on_tool_call: Optional[Callable[..., None]] = None,
                    on_tool_start: Optional[Callable[[str, dict], None]] = None,
                    background: bool = False,
                    system_override: Optional[str] = None,
                    reserve_tokens: int = 0,
                    max_rounds: Optional[int] = None,
                    max_output_tokens: Optional[int] = None,
                    model: Optional[str] = None) -> Optional[str]:
        """스트리밍 모드로 Anthropic과 대화. history 주어지면 그 세션 history 사용(멀티세션).
        인자 의미는 OpenAI 쪽 chat_stream 과 동일하다."""
        hist = history if history is not None else self.conversation_history
        allowed = self._allowed_names(tool_groups, tool_exclude)
        self.last_error = self.last_error_message = None
        try:
            effective_system = self._effective_system_prompt(system_suffix, system_override)
            # 대화 기록에 사용자 메시지 추가(해당 세션)
            self._remember_into(hist, "user", message)

            # 메시지 포맷 변환 (고정 few-shot 을 실제 대화 앞에 둔다)
            messages = list(self.few_shot)
            for msg in _recent_within_budget(hist, _history_budget(reserve_tokens)):  # 이 세션 토큰 예산 내 최근 대화
                messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })

            # Function Calling 지원 (tools) — 이번 호출에 노출할 것만
            tools = None
            _defs = self._defs_for(tool_groups, tool_exclude)
            if _defs:
                tools = [{"name": d["name"], "description": d["description"],
                          "input_schema": d["parameters"]} for d in _defs]

            # Anthropic은 스트리밍 지원
            self.api_calls += 1        # ORC-R1-d 콜 수 계측
            with self.client.messages.stream(
                model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                max_tokens=500,
                system=effective_system,
                messages=messages,
                tools=tools
            ) as stream:
                full_response = ""
                tool_uses = []
                current_tool_use = None
                
                for event in stream:
                    # content_block_delta 를 한 분기에서 모두 처리한다. 예전에는 elif 로
                    # 같은 타입을 두 번 잡아 **뒤쪽이 영원히 도달 불가**였고, 그 결과
                    # input_json_delta 가 한 글자도 안 쌓여 도구 인자가 항상 {} 였다.
                    if event.type == "content_block_delta":
                        dtype = getattr(event.delta, "type", None)
                        if dtype == "text_delta":
                            text = event.delta.text
                            full_response += text
                            if on_chunk:
                                on_chunk(text)
                        elif dtype == "input_json_delta" and current_tool_use is not None:
                            current_tool_use["_raw"] += getattr(event.delta, "partial_json", "") or ""
                    elif event.type == "content_block_start":
                        if event.content_block.type == "tool_use":
                            current_tool_use = {
                                "id": event.content_block.id,
                                "name": event.content_block.name,
                                "input": {},
                                "_raw": "",          # input_json_delta 누적 버퍼
                            }
                            tool_uses.append(current_tool_use)
                    elif event.type == "content_block_stop":
                        if current_tool_use is not None:
                            raw = current_tool_use.pop("_raw", "") or ""
                            try:
                                current_tool_use["input"] = json.loads(raw) if raw.strip() else {}
                            except Exception:
                                logger.warning("tool_use 인자 JSON 파싱 실패(%s): %r",
                                               current_tool_use.get("name"), raw[:200])
                                current_tool_use["input"] = {}
                            current_tool_use = None
                
                # Function Calling이 있었으면 처리
                if tool_uses:
                    # assistant 턴에 **tool_use 블록을 반드시 포함**해야 한다. 텍스트만 넣고
                    # tool_result 를 보내면 Anthropic 메시지 규약 위반(400)이라 두 번째
                    # 스트림이 통째로 실패하고, 예외를 삼켜 응답이 None 이 된다
                    # -> 화면에 "응답 생성에 실패했습니다". 비스트리밍 chat() 은 원래
                    # response.content 를 그대로 넣어 정상이었다(이 경로만의 결함).
                    assistant_content = []
                    if full_response:
                        assistant_content.append({"type": "text", "text": full_response})
                    for tu in tool_uses:
                        assistant_content.append({
                            "type": "tool_use", "id": tu["id"],
                            "name": tu["name"], "input": tu.get("input", {}),
                        })
                    messages.append({"role": "assistant", "content": assistant_content})

                    # tool_result 는 한 user 턴에 모아 보낸다(호출 개수만큼 턴을 쪼개지 않는다).
                    result_blocks = []
                    for tool_use in tool_uses:
                        function_name = tool_use["name"]
                        function_args = tool_use.get("input", {})
                        if on_tool_start:
                            try:
                                on_tool_start(function_name, function_args)
                            except Exception as _e:
                                logger.debug("on_tool_start 훅 오류(무시): %s", _e)
                        _t0 = time.monotonic()
                        _st = {}
                        function_result = self._execute_function(
                            function_name, function_args,
                            allowed=allowed, background=background, status=_st)
                        _elapsed_ms = int((time.monotonic() - _t0) * 1000)
                        if on_tool_call:
                            try:
                                on_tool_call(function_name, function_args,
                                             function_result, _elapsed_ms,
                                             _st.get("ok", True))
                            except Exception as _e:
                                logger.debug("on_tool_call 훅 오류(무시): %s", _e)
                        result_blocks.append({
                            "type": "tool_result",
                            "tool_use_id": tool_use["id"],
                            "content": function_result,
                        })
                    messages.append({"role": "user", "content": result_blocks})
                    
                    # 함수 실행 결과를 포함하여 다시 호출 (스트리밍)
                    self.api_calls += 1        # ORC-R1-d 콜 수 계측
                    with self.client.messages.stream(
                        model=self.model if hasattr(self, 'model') else "claude-3-sonnet-20240229",
                        max_tokens=500,
                        system=effective_system,
                        messages=messages,
                        tools=tools
                    ) as stream2:
                        full_response = ""
                        for text in stream2.text_stream:
                            full_response += text
                            if on_chunk:
                                on_chunk(text)
            
            # 빈 답은 기록하지 않는다 — 둘째 도구 라운드의 tool_use 는 이 경로가 처리하지 못해(한 라운드만) 빈 문자열이
            # 남는데, 그걸 history 에 넣으면 이후 요청이 빈 content 로 400 이 나 그 대화가 재시작 전까지 계속
            # 실패했다(감사). 방금 넣은 사용자 메시지도 거둬 들이고 실패로 돌려준다.
            if not (full_response or "").strip():
                if hist and hist[-1].get("role") == "user" and hist[-1].get("content") == message:
                    hist.pop()
                self.last_error_message = ("답이 비어 있었습니다 — 도구를 여러 번 이어 써야 하는 요청은 이 제공자"
                                           "(Anthropic API)에서 한 번만 처리됩니다. 더 작게 나눠 물어봐 주세요.")
                return None

            # 대화 기록에 추가(해당 세션)
            self._remember_into(hist, "assistant", full_response)

            logger.info(f"LLM 스트리밍 응답 완료: {full_response[:50]}...")
            return full_response
            
        except Exception as e:
            logger.error(f"LLM 스트리밍 통신 오류: {e}")
            return None


def create_llm_client(provider: str = "openai", api_key: Optional[str] = None,
                      model: Optional[str] = None,
                      aux_model: Optional[str] = None) -> LLMClient:
    """LLM 클라이언트 생성 팩토리 함수. aux_model 은 내부 처리용(JSON 추출·배경 작업)."""
    if provider.lower() == "openai":
        client = OpenAILLMClient(api_key=api_key, model=model or "gpt-3.5-turbo",
                                 aux_model=aux_model)
    elif provider.lower() == "anthropic" or provider.lower() == "claude":
        client = AnthropicLLMClient(api_key=api_key,
                                    model=model or "claude-3-sonnet-20240229",
                                    aux_model=aux_model)
    elif provider.lower() == "claude_code":
        # 구독 로그인으로 도는 Claude Code. api_key 는 쓰지 않는다(OpenAI 키는 임베딩용으로 남는다).
        # SDK 는 이 provider 를 고를 때만 import 한다 — openai 사용자에게 의존성을 강요하지 않는다.
        from .llm_claude_code import ClaudeCodeLLMClient, DEFAULT_MODEL, DEFAULT_AUX_MODEL as _CC_AUX
        from .llm_claude_code import _ALIASES as _CC_ALIASES

        def _claude_name(m):
            return bool(m) and (m.startswith("claude-") or m in _CC_ALIASES)

        # provider 만 바꾸고 모델 칸에 'gpt-4o' 가 남아 있는 경우가 흔하다. 그대로 보내면
        # Claude Code 가 모르는 모델이라 첫 턴부터 실패한다.
        if not _claude_name(model):
            if model:
                logger.warning("claude_code 에 맞지 않는 모델 '%s' → %s 로 대체", model, DEFAULT_MODEL)
            model = DEFAULT_MODEL
        if aux_model and not _claude_name(aux_model):
            logger.warning("claude_code 에 맞지 않는 보조 모델 '%s' → %s 로 대체", aux_model, _CC_AUX)
            aux_model = _CC_AUX
        client = ClaudeCodeLLMClient(model=model, aux_model=aux_model or _CC_AUX)
    else:
        raise ValueError(f"지원하지 않는 LLM 제공자: {provider}")
    
    return client

