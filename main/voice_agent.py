"""main/voice_agent.py — 음성(TTS) 전용 에이전트.

화면에는 메인 LLM 의 한국어 답변을 그대로 표시하고, '음성'은 이 에이전트가 따로 만든다.
메인 답변(+상황)을 입력으로 받아, '설정 > 음성 > TTS 시스템 프롬프트'에 적힌 캐릭터/지시에
따라 캐릭터 말투의 일본어 대사를 생성한다(정보밀도에 맞춰 길이 조절). 한국어는 발화하지 않는다.

대화 기록·도구 없이 1회성 호출(llm_client.complete)만 쓰므로 메인 대화 맥락을 오염시키지 않는다.
"""
from __future__ import annotations

import logging
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# 'TTS 시스템 프롬프트'가 비어 있을 때 쓰는 기본값. 설정 창에서 사용자가 편집할 수 있다.
DEFAULT_TTS_SYSTEM_PROMPT = """너는 사용자의 AI 비서 캐릭터다. 친근하고 다정한 여동생 같은 말투를 쓴다.
지금 화면에는 [한국어 답변]이 표시되어 있고, 너는 그 내용을 바탕으로 '음성'으로만 말한다.

반드시 지킬 규칙:
- 오직 일본어로만 말한다. 한글을 단 한 글자도 쓰지 않는다.
- [한국어 답변]의 핵심 정보를 담는다. 정보가 많으면 충분히, 단순하면 짧게 말한다(정보밀도에 맞춰 길이 조절). 불필요하게 늘이지 않는다.
- 단순 직역이 아니라, 캐릭터의 성격·인칭·어미가 드러나는 자연스러운 일본어로 옮긴다.
- 머리말·설명·따옴표·마크다운 없이, 실제로 말할 대사 그 자체만 출력한다."""


class VoiceAgent:
    """메인 답변을 바탕으로 캐릭터 일본어 음성 대사를 생성하는 에이전트.

    get_client: 현재 LLM 클라이언트를 돌려주는 콜러블(재설정으로 교체돼도 항상 최신을 봄).
    get_prompt: 현재 TTS 시스템 프롬프트를 돌려주는 콜러블(설정 값 또는 기본값).
    """

    def __init__(self, get_client: Callable[[], object], get_prompt: Callable[[], str]):
        self._get_client = get_client
        self._get_prompt = get_prompt

    def generate_line(self, user_message: str = "", answer: str = "", situation: str = "") -> str:
        """발화할 일본어 대사를 생성해 반환. 불가/실패 시 빈 문자열(→ 발화 안 함)."""
        client = None
        try:
            client = self._get_client()
        except Exception:
            client = None
        if client is None or not hasattr(client, "complete"):
            return ""

        try:
            system_prompt = (self._get_prompt() or "").strip()
        except Exception:
            system_prompt = ""
        if not system_prompt:
            return ""
        if not (answer or "").strip() and not (user_message or "").strip():
            return ""

        parts = []
        if user_message:
            parts.append(f"[사용자 질문]\n{user_message}")
        parts.append(f"[한국어 답변]\n{answer}")
        if situation:
            parts.append(f"[상황]\n{situation}")
        user_block = "\n\n".join(parts)

        try:
            line = client.complete(system_prompt, user_block, max_tokens=300, temperature=0.8)
        except Exception as e:
            logger.error("음성 에이전트 생성 실패: %s", e)
            return ""
        return (line or "").strip()
