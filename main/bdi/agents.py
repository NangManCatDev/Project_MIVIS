"""main/bdi/agents.py — 전문 Agent 들 (설계서 §12.3).

**두 번째 Agent 를 CalendarAgent 로 하는 이유.** 도구 5개가 이미 있고 동작이 검증돼
있어서 **아키텍처만 변수로 남는다.** 여기서 실패하면 원인은 새 도구가 아니라
Agent 계층이다 — 그게 이 Phase 가 재미없는 대상을 고른 이유다.

그리고 이 Agent 가 있어야 비로소 **스코핑을 검증할 수 있다.** `ConversationalAgent` 는
전 그룹을 갖고 있어 "범위 밖 호출" 이 정의상 발생할 수 없다(ORC-708) —
그 상태로는 §15.4 지표가 vacuous 하게 통과한다.
"""
from __future__ import annotations

import logging
from typing import List

from .agent import AgentContext, AgentResult

logger = logging.getLogger(__name__)

__all__ = ["CalendarAgent", "register_builtin_agents"]


class CalendarAgent:
    """일정 조회 전담. **캘린더 도구 5개만** 쓸 수 있다.

    `tool_groups` 가 곧 권한이다. 이 Agent 가 `read_file` 을 부르려 하면
    (a) 애초에 도구 목록에 없어서 보이지 않고,
    (b) 어떻게든 이름을 지어내 불러도 `_execute_function` 의 허용목록 검사(ORC-207)가
        실행을 거부한다.
    두 겹인 이유는 **노출을 좁히는 것만으로는 실행 능력이 안 좁아지기 때문**이다(§7.6).
    """

    name = "calendar"
    capabilities: List[str] = ["calendar", "schedule"]
    tool_groups: List[str] = ["calendar"]

    SYSTEM = (
        "너는 일정 조회 담당이다. 주어진 캘린더 도구만 사용해 사실을 확인하고,\n"
        "확인한 일정을 날짜·시간·제목 위주로 건조하게 정리해라.\n"
        "일정을 만들거나 고치거나 지우려 하지 마라 — 너에게는 조회 도구밖에 없다.\n"
        "사용자에게 말을 거는 문장은 쓰지 마라. 이 출력은 작업 기록으로 저장된다.\n"
    )

    def run(self, goal: str, ctx: AgentContext) -> AgentResult:
        if ctx.should_stop():
            return AgentResult("failed", "", error="cancelled")
        why = ctx.budget.exhausted()
        if why:
            return AgentResult("failed", "", error="budget:" + why)

        try:
            out = ctx.chat("일정 관련 작업: " + goal, system_suffix=self.SYSTEM)
        except Exception as e:
            logger.warning("CalendarAgent 실행 실패: %s", e, exc_info=True)
            return AgentResult("failed", "", error=str(e)[:200])

        if ctx.should_stop():
            return AgentResult("failed", "", error="cancelled")
        text = (out or "").strip()
        if not text:
            return AgentResult("failed", "", error="빈 응답")     # ORC-501-b

        # ORC-508 — 승인 필요 도구를 만나 멈춘 경우. 현재 도구는 전부 읽기 전용이라
        # 이 분기는 **아직 발동하지 않는다.** 배선만 깔아 두는 이유는 §12.5 다:
        # 쓰기 도구가 하나라도 추가된 뒤에 판정 지점을 만들면 이미 늦다 —
        # 그 사이에 만들어진 Agent 들이 전부 '승인 없이 실행해도 된다' 는 가정 위에 선다.
        if ctx.pending_approval:
            ctx.remember("obstacle", "승인 대기: " + "; ".join(ctx.pending_approval))
            return AgentResult("needs_user",
                               "다음 동작은 확인이 필요합니다: "
                               + ", ".join(ctx.pending_approval))

        ctx.remember("artifact", text[:1000], source_tool=self.name)
        return AgentResult("completed", text[:500], findings=[{"text": text[:500]}])


def register_builtin_agents(registry, *, enabled=None) -> List[str]:
    """ORC-503 — Agent 등록은 `MivisApp` **밖**에서. 여기가 그 밖이다.

    `enabled` 로 켤 것을 고른다(config). 목록을 주지 않으면 전부 켠다.
    반환: 실제로 등록된 이름들.
    """
    out = []
    for agent in (CalendarAgent(),):
        if enabled is not None and agent.name not in enabled:
            continue
        registry.register(agent)
        out.append(agent.name)
    return out
