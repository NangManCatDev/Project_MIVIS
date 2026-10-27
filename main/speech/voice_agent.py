"""main/speech/voice_agent.py — 음성(TTS) 전용 에이전트.

화면에는 메인 LLM 의 한국어 답변을 그대로 표시하고, '음성'은 이 에이전트가 따로 만든다.
시스템 프롬프트는 [코어 음성 규칙(CORE_VOICE_RULES, 코드 고정)] + [사용자가 '설정 > 음성 >
TTS 시스템 프롬프트'에서 편집하는 캐릭터/말투]로 합성된다. 코어 규칙이 밀도 기반 압축(1:1 번역
금지)과 수식·기호·코드 미발화, 일본어 전용을 항상 강제하므로, 사용자 캐릭터 프롬프트가 어떻든
핵심만 캐릭터 말투의 일본어로 압축해 말한다. 한국어는 발화하지 않는다.

대화 기록·도구 없이 1회성 호출(llm_client.complete)만 쓰므로 메인 대화 맥락을 오염시키지 않는다.
"""
from __future__ import annotations

import logging
import re
from typing import Callable

from .speech_text import clean_for_speech

logger = logging.getLogger(__name__)

# 코어 음성 규칙 — 사용자 프롬프트와 무관하게 코드에서 '항상' 앞에 붙여 강제하는 규칙.
# (밀도 기반 압축 + 수식·기호·코드 미발화. 사용자가 편집하는 캐릭터 프롬프트보다 우선.)
CORE_VOICE_RULES = """[음성 출력 규칙 — 무엇보다 먼저, 반드시 지킬 것]
- 오직 일본어로만 말한다. 한글을 단 한 글자도 쓰지 않는다.
- 이건 귀로 듣는 '음성'이다. 코드·명령어·수식·방정식·기호(= + / ^ ζ Σ ∑ √ 등)·URL·파일경로·
  마크다운을 절대 그대로 말하지 않는다. 꼭 필요하면 기호 대신 말로 풀어 설명한다
  (예: 코드는 "画面に書いておいたよ", "ζ(s)=0" 같은 식은 읽지 말고 "ゼータ関数がゼロになる点" 처럼).
- [한국어 답변]을 문장마다 1:1로 옮기지 마라. 핵심만 골라 '요약'해서 말한다(보통 1~3문장).
  정보가 많아도 가장 중요한 1~3가지만 짧게 전한다(정보밀도 기반). 절대 장황하게 늘이지 않는다.
- 단순 번역이 아니라, 아래 [캐릭터]의 성격·인칭·어미가 드러나는 자연스러운 일본어로 말한다.
- 머리말·설명·따옴표·마크다운 없이, 실제로 말할 대사 그 자체만 출력한다."""

# 'TTS 시스템 프롬프트' 칸이 비어 있을 때 쓰는 기본값 — 캐릭터/말투만 담당(규칙은 위 CORE 가 담당).
DEFAULT_TTS_SYSTEM_PROMPT = (
    "너는 사용자의 AI 비서 캐릭터다. 친근하고 다정한 여동생 같은 말투로, 편안한 반말 일본어로 말한다."
)

# 음성으로 읽으면 안 되는 부분을 제거하는 안전망. 모델이 규칙을 어겨 코드/수식을 포함해도
# TTS 가 'Equals/plus' 처럼 기호를 한 글자씩 읽는 사고를 막는다.
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)         # 펜스 코드블록
_MATH_RE = re.compile(r"[=+*/^<>_\\|$~∑∏∫√∞±×÷≠≈≤≥]+")   # 수식 연산자·기호

# 일본어 문장 종결부호 — 스트리밍 중 문장 단위로 잘라 TTS 로 조기 발화하기 위함.
_SENT_ENDERS = "。！？!?"
_SENT_RE = re.compile(r"[^。！？!?]*[。！？!?]")


def _strip_unspeakable(text: str) -> str:
    """발화 대사에서 코드블록·백틱·수식 기호를 제거하고 한 흐름으로 다듬는다."""
    # 마크다운부터 말로 — 아래 수식 기호 제거가 '/' 를 지워 링크가 'https:x.coma' 로 망가지기 전에.
    s = clean_for_speech(text)
    s = _FENCE_RE.sub(" ", s)                  # 펜스 코드블록 통째 제거
    s = s.replace("`", "")                     # 남은 백틱 제거(내용은 유지)
    s = _MATH_RE.sub(" ", s)                   # 수식 연산자/기호 제거(오독 방지)
    s = re.sub(r"[ \t]*\r?\n[ \t]*", " ", s)   # 줄바꿈 → 공백(코드/수식 줄이 문장으로 쪼개지지 않게)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


class VoiceAgent:
    """메인 답변을 바탕으로 캐릭터 일본어 음성 대사를 생성하는 에이전트.

    get_client: 현재 LLM 클라이언트를 돌려주는 콜러블(재설정으로 교체돼도 항상 최신을 봄).
    get_prompt: 현재 TTS 시스템 프롬프트를 돌려주는 콜러블(설정 값 또는 기본값).
    """

    def __init__(self, get_client: Callable[[], object], get_prompt: Callable[[], str]):
        self._get_client = get_client
        self._get_prompt = get_prompt

    def _build(self, user_message: str, answer: str, situation: str):
        """시스템 프롬프트(코어 규칙 + 캐릭터)와 사용자 블록을 만든다.
        사용자 편집 칸은 '캐릭터'만 담당하고, 코어 규칙(밀도 압축·기호 미발화)을 항상 앞에 붙여 강제한다."""
        try:
            character = (self._get_prompt() or "").strip()
        except Exception:
            character = ""
        if not character:
            character = DEFAULT_TTS_SYSTEM_PROMPT
        system_prompt = f"{CORE_VOICE_RULES}\n\n[캐릭터]\n{character}"
        parts = []
        if user_message:
            parts.append(f"[사용자 질문]\n{user_message}")
        parts.append(f"[한국어 답변]\n{answer}")
        if situation:
            parts.append(f"[상황]\n{situation}")
        return system_prompt, "\n\n".join(parts)

    def generate_line(self, user_message: str = "", answer: str = "", situation: str = "") -> str:
        """발화할 일본어 대사를 한 번에 생성(비스트리밍). 불가/실패 시 빈 문자열(→ 발화 안 함)."""
        try:
            client = self._get_client()
        except Exception:
            client = None
        if client is None or not hasattr(client, "complete"):
            return ""
        if not (answer or "").strip() and not (user_message or "").strip():
            return ""
        system_prompt, user_block = self._build(user_message, answer, situation)
        try:
            # max_tokens 로 길이 상한을 둬 장황한 1:1 번역을 강제로 막는다(압축 유도).
            line = client.complete(system_prompt, user_block, max_tokens=180, temperature=0.8)
        except Exception as e:
            logger.error("음성 에이전트 생성 실패: %s", e)
            return ""
        return _strip_unspeakable((line or "").strip())

    def generate_stream(self, user_message: str = "", answer: str = "",
                        on_sentence=None, situation: str = "") -> str:
        """스트리밍 생성 — 일본어 문장(。！？)이 완성될 때마다 on_sentence(정제된 문장)를 호출한다.
        LLM 이 뒷문장을 생성하는 동안 앞문장을 먼저 TTS 로 발화(생성↔합성 겹침)하기 위함. 전체 텍스트 반환.
        complete_stream 미지원 클라이언트는 generate_line 으로 폴백(통째로 한 번 전달)."""
        try:
            client = self._get_client()
        except Exception:
            client = None
        if client is None or not hasattr(client, "complete_stream"):
            line = self.generate_line(user_message, answer, situation)
            if line and on_sentence:
                on_sentence(line)
            return line
        if not (answer or "").strip() and not (user_message or "").strip():
            return ""
        system_prompt, user_block = self._build(user_message, answer, situation)

        buf = [""]

        def feed(delta):
            buf[0] += delta
            s = buf[0]
            idx = -1
            for ch in _SENT_ENDERS:                  # 가장 뒤쪽 종결부호까지가 '완성된 문장들'
                p = s.rfind(ch)
                if p > idx:
                    idx = p
            if idx < 0:
                return
            complete, buf[0] = s[:idx + 1], s[idx + 1:]
            for sent in _SENT_RE.findall(complete):
                clean = _strip_unspeakable(sent)
                if clean and on_sentence:
                    on_sentence(clean)

        try:
            full = client.complete_stream(system_prompt, user_block,
                                          on_chunk=feed, max_tokens=180, temperature=0.8)
        except Exception as e:
            logger.error("음성 에이전트 스트리밍 실패: %s", e)
            full = ""
        # 마지막 종결부호 없는 잔여 문장 flush
        rem = _strip_unspeakable(buf[0].strip())
        if rem and on_sentence:
            on_sentence(rem)
        return full
