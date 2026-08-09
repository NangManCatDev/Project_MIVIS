"""main/bdi/agent.py — Agent 계약과 첫 Agent (설계서 §12).

**첫 Agent 를 `ConversationalAgent` 로 하는 이유**(ORC-505). 이것은 기존 LLM 턴을
그대로 감싼 것이라 새 기능이 하나도 없다. 그게 요점이다 — ResearchAgent 처럼 도구가
아직 하나도 없는 것을 첫 대상으로 삼으면 *새 기능 개발*과 *새 아키텍처 검증*이 뒤섞여
실패했을 때 원인을 못 가른다. **첫 검증은 재미없는 것으로 한다.**

**이 Agent 만으로는 도구 스코핑이 검증되지 않는다.** 전 그룹을 갖고 있어 "범위 밖
호출" 이 정의상 발생할 수 없다(ORC-708). 그래서 Phase 6b 가 따로 있다.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

__all__ = ["RunBudget", "AgentContext", "AgentResult", "ConversationalAgent"]


@dataclass
class RunBudget:
    """run 하나가 쓸 수 있는 총량 (ORC-512 (c) 예산 소진).

    **경계가 없으면 백그라운드 run 은 조용히 무한히 돈다.** 사용자는 그것이 도는지도
    모르고, 토큰만 계속 나간다. 셋 중 하나라도 넘으면 멈춘다.
    """

    max_tool_calls: int = 12
    max_seconds: float = 180.0
    max_llm_rounds: int = 6
    started_at: float = field(default_factory=time.monotonic)
    tool_calls: int = 0
    llm_rounds: int = 0

    def exhausted(self) -> Optional[str]:
        """소진 사유. 아직 여유가 있으면 None."""
        if self.tool_calls >= self.max_tool_calls:
            return "max_tool_calls(%d)" % self.max_tool_calls
        if self.llm_rounds >= self.max_llm_rounds:
            return "max_llm_rounds(%d)" % self.max_llm_rounds
        if (time.monotonic() - self.started_at) >= self.max_seconds:
            return "max_seconds(%.0f)" % self.max_seconds
        return None

    @property
    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started_at) * 1000)


@dataclass
class AgentResult:
    """Agent 가 돌려주는 것. `status` 가 그대로 의도의 다음 상태가 된다.

    `needs_user` 는 **실패가 아니다** — 판단이 필요해 사람에게 되묻는 상태이고,
    §13.6 대로 의도는 `suspended` 로 가고 followup 발화를 요청한다.
    """

    status: str                                  # completed | failed | needs_user
    summary: str = ""
    findings: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class AgentContext:
    """Agent 가 세상에 닿는 유일한 통로.

    Agent 가 `MivisApp` 을 직접 만지지 못하게 하는 것이 목적이다 — 그래야 Agent 를
    앱 없이 테스트할 수 있고(§18), 권한(도구 그룹)이 인자 하나로 강제된다.
    """

    intention_id: str
    conversation_id: str
    store: Any                                   # IntentionStore — 기억 읽기/쓰기
    llm: Any                                     # LLMClient
    emit: Callable[[str, dict], None] = lambda k, p: None
    should_stop: Callable[[], bool] = lambda: False
    budget: RunBudget = field(default_factory=RunBudget)
    tool_groups: Optional[Sequence[str]] = None  # None = 전 그룹 (ConversationalAgent)
    # 이번 run 에서 **승인이 필요해 실행되지 않은** 도구들 (ORC-508).
    # 비어 있지 않으면 Agent 는 completed 가 아니라 needs_user 로 끝나야 한다.
    pending_approval: List[str] = field(default_factory=list)

    # ── 기억 ─────────────────────────────────────────────────────────────────
    def remember(self, kind: str, text: str, source_tool: Optional[str] = None) -> None:
        try:
            self.store.add_memory(self.intention_id, self.conversation_id,
                                  kind, text, source_tool=source_tool)
        except Exception as e:
            logger.debug("기억 저장 실패(무시): %s", e)

    def recall(self, limit: int = 8) -> List[Dict[str, Any]]:
        try:
            return self.store.memory(self.intention_id, limit=limit)
        except Exception:
            return []

    # ── LLM ──────────────────────────────────────────────────────────────────
    def chat(self, message: str, system_suffix: Optional[str] = None) -> Optional[str]:
        """이 Agent 의 권한 안에서 LLM 한 라운드.

        **`history=[]` 를 넘긴다** — Agent 의 작업은 사용자 대화 기록에 섞이면 안 된다.
        섞이면 (a) 백그라운드가 쓴 말이 다음 채팅 턴의 문맥이 되고 (b) 동시에 도는
        두 주체가 같은 리스트를 쓴다.

        `background=True` 라 승인 필요 도구는 실행되지 않는다(ORC-508 대비).
        """
        self.budget.llm_rounds += 1

        def _tool(name, args, result, elapsed_ms, ok=True):
            self.budget.tool_calls += 1
            self.emit("act", {"name": name, "elapsed_ms": elapsed_ms,
                              "state": "go" if ok else "fail"})
            # ORC-508 — 승인 필요 도구는 background=True 라 **실행되지 않았다.**
            # 거부 문구를 파싱하지 않고 메타를 직접 본다(문구를 다듬으면 깨진다).
            try:
                if self.llm.requires_approval(name):
                    self.pending_approval.append(name)
                    return
            except Exception:
                pass
            # breadcrumb 은 Agent 도 남긴다 — 무엇을 읽었는지가 §11 의 목적이다.
            self.remember("breadcrumb", "%s → %dms" % (name, elapsed_ms), source_tool=name)

        return self.llm.chat_stream(
            message, on_chunk=None, system_suffix=system_suffix,
            history=[], tool_groups=self.tool_groups,
            on_tool_call=_tool, background=True)


# ─────────────────────────────────────────────────────────────────────────────
class ConversationalAgent:
    """capability 가 없거나 해소되지 않은 의도를 담당한다 (ORC-505).

    하는 일은 **기존 LLM 턴 한 번**이다. 그 이상을 하지 않는 것이 설계다 —
    BDI→Agent→LLM→Tool 경로가 실제로 도는지를 이것으로 검증하고, 그 다음에야
    전문 Agent 를 얹는다.
    """

    name = "conversational"
    capabilities: List[str] = []      # 아무 capability 도 주장하지 않는다 (폴백 전용)
    tool_groups = None                # 전 그룹 — 그래서 스코핑 검증은 못 한다(6b)

    SYSTEM = (
        "너는 지금 사용자와 대화하는 중이 아니라, 맡은 작업을 **혼자 수행하는 중**이다.\n"
        "아래 목표를 위해 필요한 도구를 사용해 조사·정리하고, 결과를 사실 위주로 정리해라.\n"
        "사용자에게 말을 거는 문장(인사·질문·확인)은 쓰지 마라 — 이 출력은 화면에 바로\n"
        "표시되지 않고 작업 기록으로 저장된다. 알아낸 것이 없으면 없다고 적어라.\n"
    )

    def run(self, goal: str, ctx: AgentContext) -> AgentResult:
        if ctx.should_stop():
            return AgentResult("failed", "", error="cancelled")
        why = ctx.budget.exhausted()
        if why:
            return AgentResult("failed", "", error="budget:" + why)

        past = ctx.recall(limit=8)
        known = "\n".join("- " + (m.get("text") or "")[:200] for m in past)
        suffix = ("\n\n[이미 알아낸 것]\n" + known) if known else ""

        try:
            out = ctx.chat("작업 목표: " + goal, system_suffix=self.SYSTEM + suffix)
        except Exception as e:
            logger.warning("ConversationalAgent 실행 실패: %s", e, exc_info=True)
            return AgentResult("failed", "", error=str(e)[:200])

        if ctx.should_stop():
            return AgentResult("failed", "", error="cancelled")
        text = (out or "").strip()
        if not text:
            # 빈 응답은 **실패다.** completed 로 닫으면 아무것도 안 하고 "다 했다" 가 된다.
            return AgentResult("failed", "", error="빈 응답")

        if ctx.pending_approval:                        # ORC-508
            ctx.remember("obstacle", "승인 대기: " + "; ".join(ctx.pending_approval))
            return AgentResult("needs_user",
                               "다음 동작은 확인이 필요합니다: "
                               + ", ".join(ctx.pending_approval))

        ctx.remember("artifact", text[:1000])
        return AgentResult("completed", text[:500],
                           findings=[{"text": text[:500]}])
