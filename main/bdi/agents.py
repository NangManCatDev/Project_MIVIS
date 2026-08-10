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

    # 캐릭터 프롬프트를 **대체**하는 전체 지시(접미사 아님) — 스스로 완결돼야 한다.
    SYSTEM = (
        "너는 일정 조회 담당 실행기다. 대화가 아니라 조회 작업을 수행한다.\n"
        "\n"
        "1. **캘린더 도구를 실제로 호출**해 사실을 확인해라. 호출 없이 답하지 마라.\n"
        "2. 확인한 일정을 날짜·시간·제목 위주로 건조하게 정리해라.\n"
        "3. 일정을 만들거나 고치거나 지우려 하지 마라 — 조회 도구밖에 없다.\n"
        "4. 이 작업이 일정과 무관하면 **도구를 쓰지 말고 그렇게 말해라** — 담당이\n"
        "   아니라는 사실이 곧 결과다. 아는 척 답하지 마라.\n"
        "5. 인사·감정표현·말투 연기·감정 태그를 쓰지 마라. 이 출력은 작업 기록이다.\n"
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

        # **자기 도구를 하나도 안 썼으면 그 일을 한 것이 아니다.**
        #
        # 실사용에서 이걸로 크게 틀렸다: capability enum 에 탈출구가 없어 모델이
        # "논문 찾기" 에 `schedule` 을 골랐고, 이 Agent 가 배정돼 캘린더 도구를
        # 하나도 안 쓴 채 *"저는 일정만 봅니다"* 라고 정중히 거절했다. 그런데 응답이
        # 비어 있지 않다는 이유로 **completed** 로 닫혔고, 선제 발화는 목표 문장에서
        # 만들어져 *"논문들 찾았어요"* 라고 말했다 — 시스템이 사용자에게 거짓말을 했다.
        #
        # 거절은 자연어라 문구로 잡을 수 없다. 대신 **구조로 잡는다**: 전문 Agent 가
        # 자기 도구를 한 번도 안 불렀다면 담당이 아니었다는 뜻이다.
        if ctx.budget.tool_calls == 0:
            logger.info("CalendarAgent: 캘린더 도구를 쓰지 않고 끝남 — 담당 아님으로 처리")
            return AgentResult(
                "failed", "",
                error="이 작업은 일정 담당이 처리할 수 있는 종류가 아닙니다(도구 미사용).")

        # 여기는 도구를 실제로 썼음이 위에서 보장된다(tool_calls == 0 이면 이미 failed).
        ctx.remember("artifact", text[:1000], source_tool=self.name)
        return AgentResult("completed", text[:500])   # findings 중복 저장 금지 — 정본은 artifact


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
