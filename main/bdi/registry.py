"""main/bdi/registry.py — capability → Agent 조회 (설계서 §12.2, §12.4).

**이 파일의 전부는 ORC-506 한 줄이다: 어느 경로로도 예외를 던지지 않는다.**
LLM 은 `capability` 에 임의 문자열을 넣을 수 있다 — 오타, 없는 기능, 환각.
그때 앱이 죽거나 의도가 멈추면 안 된다. 폴백하고, **폴백했다는 사실을 남긴다.**
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = ["AgentRegistry"]


class AgentRegistry:
    """capability 로 Agent 를 찾는다. 못 찾으면 폴백 Agent 를 준다."""

    def __init__(self, fallback=None):
        self._by_capability: Dict[str, Any] = {}
        self._by_name: Dict[str, Any] = {}
        self._fallback = fallback

    # ── 등록 ─────────────────────────────────────────────────────────────────
    def register(self, agent) -> None:
        """ORC-503 — 등록은 `MivisApp` **외부**에서 이뤄진다. 여기는 그 받는 쪽이다."""
        name = getattr(agent, "name", None)
        if not name:
            raise ValueError("Agent 에 name 이 없습니다")
        self._by_name[name] = agent
        for cap in (getattr(agent, "capabilities", None) or []):
            cap = str(cap).strip()
            if not cap:
                continue
            if cap in self._by_capability and self._by_capability[cap] is not agent:
                logger.warning("capability 중복 등록: %s (%s → %s)", cap,
                               self._by_capability[cap].name, name)
            self._by_capability[cap] = agent

    def set_fallback(self, agent) -> None:
        self._fallback = agent
        self._by_name[getattr(agent, "name", "fallback")] = agent

    # ── 조회 ─────────────────────────────────────────────────────────────────
    def capabilities(self) -> List[str]:
        """ORC-506-a — `start_intention` 의 capability enum 이 이것으로 만들어진다.

        스키마가 오답을 **애초에 못 내게** 막는 것이 1차 방어이고, `resolve` 의
        폴백이 2차 방어다. 둘 다 필요하다 — 스키마를 안 지키는 모델이 있다.
        """
        return sorted(self._by_capability)

    def get(self, name: str):
        return self._by_name.get(name)

    def resolve(self, capability: Optional[str]) -> Tuple[Any, Optional[str]]:
        """ORC-506 3단계. 반환 `(agent, unresolved)`.

        `unresolved` 는 **해소하지 못한 원문**이다. `reserch`(오타)와
        `image_generation`(없는 기능 요청)은 완전히 다른 신호다 — 전자는 프롬프트
        문제고 후자는 **사용자가 원하는 다음 Agent 를 알려주는 로드맵**이라,
        뭉개서 `unknown` 으로 기록하면 그 정보가 사라진다.
        """
        cap = (capability or "").strip()
        # 'none' 은 enum 의 탈출구다(ORC-506-c). 도구 쪽에서 이미 걸러지지만 여기서도
        # 막는다 — 저장된 옛 행이나 manual 생성이 그대로 들어올 수 있다.
        if cap.lower() in ("none", "null", "없음"):
            cap = ""
        if not cap:
            return self._fallback, None                       # 1. 미지정
        agent = self._by_capability.get(cap)
        if agent is not None:
            return agent, None                                # 2. 있음
        logger.info("capability 미해소: %r → 폴백", cap)
        return self._fallback, cap                            # 3. 오타·환각

    def __len__(self) -> int:
        return len(self._by_name)
