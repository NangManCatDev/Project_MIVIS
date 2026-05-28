"""프롬프트 노드 실행기.

각 BDI 노드 = prompts/<name>.txt 템플릿. [[VAR]] 토큰을 실제 값으로 치환해
LLM 에 보내고, 응답에서 JSON 객체 하나를 파싱한다. (노드 로직은 코드가 아니라
프롬프트에 있다 — 여기는 로드/치환/파싱만 담당하는 얇은 글루.)
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_TOKEN_RE = re.compile(r"\[\[[A-Z_]+\]\]")

_SYSTEM = (
    "당신은 BDI 파이프라인의 한 구성요소입니다. 주어진 지시를 정확히 따르고, "
    "오직 지정된 형식의 JSON 객체 하나만 출력하세요. 코드블록 표시나 추가 설명을 붙이지 마세요."
)


def _extract_json(text: str) -> Optional[dict]:
    """LLM 응답에서 첫 번째 균형 잡힌 JSON 객체를 추출(문자열 내 중괄호 무시)."""
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s[:4].lower() == "json":
            s = s[4:]
    start = s.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


class Nodes:
    """프롬프트 노드 모음. connector 는 .ask(prompt, system)->str 를 제공해야 한다."""

    def __init__(self, connector, prompts_dir: Optional[Path] = None):
        self.connector = connector
        self.dir = Path(prompts_dir) if prompts_dir else _PROMPTS_DIR
        self._cache: Dict[str, str] = {}

    def _template(self, name: str) -> str:
        if name not in self._cache:
            path = self.dir / f"{name}.txt"
            self._cache[name] = path.read_text(encoding="utf-8")
        return self._cache[name]

    def _fill(self, template: str, vars: Dict[str, Any]) -> str:
        out = template
        for key, val in vars.items():
            out = out.replace(f"[[{key}]]", "" if val is None else str(val))
        out = _TOKEN_RE.sub("", out)  # 미사용 토큰 제거
        return out

    def run(self, name: str, fallback: Optional[dict] = None, **vars: Any) -> dict:
        """노드 실행 → 파싱된 JSON dict. 실패 시 fallback(또는 {})."""
        prompt = self._fill(self._template(name), vars)
        try:
            raw = self.connector.ask(prompt, _SYSTEM)
        except Exception as e:  # API 실패
            logger.error("노드 '%s' LLM 호출 실패: %s", name, e)
            return dict(fallback) if fallback else {}
        parsed = _extract_json(raw)
        if parsed is None:
            logger.warning("노드 '%s' JSON 파싱 실패. 원문: %s", name, raw[:200])
            return dict(fallback) if fallback else {"_raw": raw}
        return parsed
