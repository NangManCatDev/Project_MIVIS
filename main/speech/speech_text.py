"""
main/speech/speech_text.py — TTS 로 보내기 전에 마크다운을 걷어 '말할 글'로 만든다.

왜: 답변은 화면용이라 **강조**·# 제목·- 목록·[링크](주소)·`코드`·표가 섞여 온다. 그대로 엔진에 가면
기호를 읽거나(별표·샵) 주소를 한 글자씩 읽는다. 일본어 대사 정리(voice_agent._strip_unspeakable)는
수식 기호를 지우면서 '/' 까지 지워, 링크가 'https:x.coma' 처럼 망가진 채 읽혔다 — 그래서 이 정리는
**기호를 지우기 전에** 먼저 돈다. VoiceSynthesis.synthesize() 입구에서도 한 번 더 돈다(모든 경로의
마지막 안전망 — 일반 답·선제 발화·브리핑·통화). 두 번 돌려도 결과가 같다.

남기는 것: 강조·링크·제목·목록·인용의 **글자 내용**. 지우는 것: 표시 기호, 주소, 코드 블록, HTML 태그,
표 구분선. snake_case 같은 낱말 속 밑줄은 건드리지 않는다. [emotion:xxx] 태그는 app 이 따로 지운다.
"""
from __future__ import annotations

import re

_FENCE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)        # 코드 블록 — 통째로(말로 읽을 수 없다)
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")                 # ![설명](주소) → 설명
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)")    # [글](주소) → 글
_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")               # [글][1] → 글
_AUTOLINK = re.compile(r"<(?:https?://|mailto:)[^>]+>")         # <https://…>
# 맨 주소 — 주소 글자는 ASCII 로만 잡는다. 예전 `\b…\S+` 는 공백 없는 일·한 문장을 다음 공백까지 통째로
# 지웠고(「https://x.com」を開いてね。次は… → 뒷문장까지), CJK 글자에 바로 붙은 주소(詳しくはhttps://…)는
# \b 가 서지 않아 아예 못 잡았다(감사). 앞쪽은 영숫자만 아니면 된다.
_URL = re.compile(r"(?<![A-Za-z0-9])(?:https?://|www\.)[A-Za-z0-9\-._~:/?#@!$&'*+,;=%()]+", re.I)
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")                        # <br> <b> …
_INLINE_CODE = re.compile(r"`([^`]*)`")                         # `글` → 글
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")            # **글** __글__
_ITALIC_STAR = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")
_ITALIC_UND = re.compile(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")   # 낱말 속 밑줄(snake_case)은 그대로
_STRIKE = re.compile(r"~~(.+?)~~")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", re.M)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+•·]|\d{1,3}[.)])\s+", re.M)
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$", re.M)
_HRULE = re.compile(r"^\s{0,3}(?:[-*_]\s*){3,}$", re.M)
_TASK = re.compile(r"\[[ xX]\]\s+")                             # - [ ] 할 일


def clean_for_speech(text: str) -> str:
    """마크다운 표시를 걷어낸 '말할 글'. 줄은 공백 하나로 잇는다(엔진이 한 흐름으로 읽게)."""
    if not text:
        return ""
    s = str(text)
    s = _FENCE.sub(" ", s)
    s = _IMAGE.sub(r"\1", s)
    s = _LINK.sub(r"\1", s)
    s = _REF_LINK.sub(r"\1", s)
    s = _AUTOLINK.sub(" ", s)
    s = _URL.sub(" ", s)
    s = _HTML.sub(" ", s)
    s = _INLINE_CODE.sub(r"\1", s)
    s = _TABLE_RULE.sub("", s)
    s = _HRULE.sub("", s)
    s = _HEADING.sub(r"\1", s)
    s = _QUOTE.sub("", s)
    s = _BULLET.sub("", s)
    s = _TASK.sub("", s)
    for _ in range(2):                       # **_겹친 강조_** 까지
        s = _BOLD.sub(r"\2", s)
        s = _ITALIC_STAR.sub(r"\1", s)
        s = _ITALIC_UND.sub(r"\1", s)
    s = _STRIKE.sub(r"\1", s)
    s = s.replace("|", " ")                  # 표 칸 구분
    s = re.sub(r"[ \t]*\r?\n[ \t]*", " ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()
