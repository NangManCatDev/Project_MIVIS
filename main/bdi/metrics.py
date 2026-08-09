"""main/bdi/metrics.py — capability 예측 정확도 (설계서 §15.4, ORC-705~708).

**왜 이 모듈이 필요한가**

§15.3 의 지표 목록 전체가 "믿기 전에 잰다" 는 전략의 근거인데, v2.1 까지 이 지표는
계산 자체가 불가능했다 — `predicted_capability` 는 문자열이고 `actual_tool_calls` 는
배열이라 타입이 달라 그냥 비교할 대상이 아니었다.

여기서 둘을 잇는다. 매핑표를 손으로 유지하지 않고 **Agent.tool_groups 에서 파생**한다
(ORC-705) — 표를 따로 두면 Agent 를 바꿀 때 반드시 어긋난다.

**주의: Phase 6a 까지 이 값은 무의미하다.** `ConversationalAgent` 가 전 그룹을 갖고
있어 적중률이 항상 1.0 이고 범위 밖은 정의상 0 이다. 그래서 결과에 측정 시작 Phase 를
함께 실어 1.0 을 "라우팅이 완벽하다" 로 오독하지 않게 한다(ORC-708).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

__all__ = ["RoutingScore", "expected_tools", "score_turn"]


@dataclass
class RoutingScore:
    """한 턴의 라우팅 채점 결과."""

    capability: Optional[str]
    hit_rate: Optional[float]          # |실제 ∩ 기대| / |실제|. 도구 미호출 턴은 None
    out_of_scope: Set[str] = field(default_factory=set)
    unused: Set[str] = field(default_factory=set)
    actual: Set[str] = field(default_factory=set)
    expected: Set[str] = field(default_factory=set)
    measured_from_phase: str = "6b"    # 그 이전 구간 값은 판별력이 없다 (ORC-708)
    counted: bool = True               # 분모에 넣을 턴인가 (ORC-707)

    @property
    def scoping_leak(self) -> bool:
        """범위 밖 호출이 있으면 ORC-207(실행 시 허용목록 검사)이 새고 있다는 뜻이다.
        정확도를 논하기 전에 이것부터 0 이어야 한다."""
        return bool(self.out_of_scope)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "capability": self.capability,
            "hit_rate": self.hit_rate,
            "out_of_scope": sorted(self.out_of_scope),
            "unused": sorted(self.unused),
            "actual": sorted(self.actual),
            "expected_count": len(self.expected),
            "scoping_leak": self.scoping_leak,
            "measured_from_phase": self.measured_from_phase,
            "counted": self.counted,
        }


def expected_tools(capability: Optional[str], registry, llm_client) -> Set[str]:
    """capability 가 쓸 것으로 기대되는 도구 이름 집합.

    Agent.tool_groups → llm_client.tools_in_group 으로 **파생**한다(ORC-705).
    registry 가 아직 없는 Phase(0~5)에서는 등록된 전 도구를 기대 집합으로 본다 —
    그 구간에는 스코핑이 없으므로 그것이 사실이다.
    """
    if registry is None:
        return set(getattr(llm_client, "function_meta", {}) or {})
    agent = None
    resolve = getattr(registry, "resolve", None)
    if callable(resolve):
        agent, _unresolved = resolve(capability)
    elif hasattr(registry, "get"):
        agent = registry.get(capability)
    groups = list(getattr(agent, "tool_groups", []) or [])
    if not groups:
        return set(getattr(llm_client, "function_meta", {}) or {})
    out: Set[str] = set()
    for g in groups:
        out |= llm_client.tools_in_group(g)
    return out


def score_turn(capability: Optional[str],
               actual_tool_names: Iterable[str],
               registry,
               llm_client,
               measured_from_phase: str = "6b") -> RoutingScore:
    """이번 턴의 라우팅을 채점한다.

    actual_tool_names 는 `on_tool_call` 이 수집한 그 턴의 도구 이름들이다.
    도구를 하나도 안 부른 턴은 **분모에서 제외**한다(ORC-707) — 대화만 한 턴을
    '예측 실패' 로 세면 지표가 오염된다.
    """
    actual = {n for n in (actual_tool_names or []) if n}
    expected = expected_tools(capability, registry, llm_client)

    if not actual:
        return RoutingScore(capability=capability, hit_rate=None,
                            actual=actual, expected=expected,
                            unused=set(expected),
                            measured_from_phase=measured_from_phase, counted=False)

    hit = actual & expected
    return RoutingScore(
        capability=capability,
        hit_rate=round(len(hit) / len(actual), 4),
        out_of_scope=actual - expected,
        unused=expected - actual,
        actual=actual,
        expected=expected,
        measured_from_phase=measured_from_phase,
        counted=True,
    )


def aggregate(scores: List[RoutingScore]) -> Dict[str, Any]:
    """여러 턴을 묶어 요약. counted=False 인 턴은 적중률 분모에서 빠진다."""
    counted = [s for s in scores if s.counted and s.hit_rate is not None]
    leaks = [s for s in scores if s.scoping_leak]
    return {
        "turns": len(scores),
        "counted": len(counted),
        "hit_rate_mean": (round(sum(s.hit_rate for s in counted) / len(counted), 4)
                          if counted else None),
        "unused_mean": (round(sum(len(s.unused) for s in counted) / len(counted), 2)
                        if counted else None),
        "scoping_leak_turns": len(leaks),
        "leaked_tools": sorted({n for s in leaks for n in s.out_of_scope}),
    }
