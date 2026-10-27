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

# 백그라운드 Agent 의 LLM 예산. 대화 경로(6라운드·500토큰)와 **일부러 다르다.**
# 라운드: 검색 1 + read_web_page(url=...) 로 페이지 1개당 1라운드 + 답 1 → 12면 논문 10편.
# 토큰: 제목·URL·요약 3줄짜리 항목이 5개면 500토큰으로는 절반도 못 쓴다.
AGENT_MAX_ROUNDS = 12
AGENT_MAX_OUTPUT_TOKENS = 1600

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
        # 닫힌(취소·drop) 의도에는 쓰지 않는다 — drop 때 지운 기억이 뒤늦은 breadcrumb 으로 되살아났다.
        try:
            if self.should_stop():
                return
        except Exception:
            pass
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

        from ..llm.llm_client import TOOL_STOPPED_PREFIX, tool_stop_when

        def _tool(name, args, result, elapsed_ms, ok=True):
            # 멈춰서 실행되지 않은 호출은 세지도 남기지도 않는다 — 예전엔 사용 횟수가 오르고 실행 안 된 도구가
            # 근거(breadcrumb)로 남았다(최종 검수).
            if isinstance(result, str) and result.startswith(TOOL_STOPPED_PREFIX):
                return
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

        # ⚠ `system_override` — 캐릭터 프롬프트를 **덧붙이는 게 아니라 대체한다**.
        #   suffix 로 붙이면 2497자 페르소나가 작업 지시를 압도해서 Agent 가 일을
        #   하는 대신 캐릭터로서 잡담한다. 실측 결과물이 그 증거였다:
        #   "조금만 기다려 주세요.[emotion:calm]" — 감정 태그까지 붙은 대사였다.
        # 대화 기본값(6라운드·500토큰)은 백그라운드 조사에 맞지 않는다.
        # 검색 1 + 페이지 N 을 쓰므로 6라운드는 논문 두어 편에서 끝나고, 500토큰은
        # 제목·URL·요약을 나열하다 잘린다 — 사용자가 받은 "구체적인 논문 제목과 링크를
        # 원하시면 추가로 검색하여 말씀드리겠습니다" 가 정확히 그 잘림이었다.
        # 여기는 백그라운드라 첫 토큰 지연 제약(ORC-R2)이 없으므로 늘려도 된다.
        # 모델도 내부 처리용(싼) 것을 쓴다. 이 경로에는 캐릭터 페르소나가 아예 없고
        # (system_override 로 대체했다), 하는 일은 검색·읽기·정리다. 대신 라운드가 많아
        # **전체 비용에서 제일 큰 항목**이다 — 한 번의 조사가 12라운드씩 재전송된다.
        # 사용자가 듣는 말(메인 대화·선제 발화·음성)은 그대로 본 모델을 쓴다.
        def _stop_reason() -> Optional[str]:
            if self.should_stop():
                return "취소됨"
            return self.budget.exhausted()

        with tool_stop_when(_stop_reason):
            return self.llm.chat_stream(
                message, on_chunk=None, system_override=system_suffix,
                history=[], tool_groups=self.tool_groups,
                on_tool_call=_tool, background=True,
                max_rounds=AGENT_MAX_ROUNDS, max_output_tokens=AGENT_MAX_OUTPUT_TOKENS,
                model=getattr(self.llm, "aux_model", None))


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

    # ⚠ 이것은 **캐릭터 프롬프트를 대체하는 전체 지시**다(접미사가 아니다).
    #   그래서 스스로 완결돼야 한다 — 페르소나·말투·감정 태그가 여기 없는 것이 요점이다.
    SYSTEM = (
        "너는 작업 실행기다. 사용자와 대화하는 중이 아니라 **맡은 일을 직접 수행하는 중**이다.\n"
        "\n"
        "규칙:\n"
        "1. **도구를 실제로 써라.** 자료가 필요하면 web_search 로 검색하고, 파일이 필요하면\n"
        "   list_directory / read_file 을 쓴다. **도구를 쓰지 않고 기억만으로 답하지 마라.**\n"
        "2. **검색 결과 페이지에서 멈추지 마라.** 검색은 링크 목록일 뿐이다. 반드시 그 중\n"
        "   최소 3개를 read_web_page(url=<링크>, query=<확인할 것>) 로 **하나씩 열어 읽어라.**\n"
        "   목록만 보고 요약하는 것은 일을 안 한 것이다.\n"
        "3. 한 번 실패해도 포기하지 마라. 어떤 사이트가 접근을 막으면 **다른 출처로** 옮겨라\n"
        "   (arxiv.org, semanticscholar.org, wikipedia 등).\n"
        "4. 출력은 **결과물 자체**다. 찾은 자료는 **번호 목록**으로, 항목마다\n"
        "   `제목 / URL / 직접 읽고 확인한 핵심 내용` 세 가지를 반드시 적어라.\n"
        "   **URL 은 실제로 연 주소를 그대로** 적는다 — 지어내거나 검색 페이지 주소를 적지 마라.\n"
        "   '자세한 것은 추가 검색이 필요하다' 같은 문장으로 끝내지 마라. 그 검색이 네 일이다.\n"
        "5. 인사·감정표현·말투 연기·「기다려 주세요」 같은 진행 예고를 쓰지 마라.\n"
        "   이 출력은 대사가 아니라 **작업 기록**이다. 감정 태그도 쓰지 않는다.\n"
        "6. 정말로 못 했으면 **무엇을 시도했고 왜 실패했는지**를 적어라. 한 것처럼 쓰지 마라.\n"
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

        # source_tool 은 **근거의 강도**다. 도구를 한 번도 안 썼으면 None 이 맞다 —
        # §11.6 이 그것을 '순수 모델 주장' 으로 보고 가장 먼저 축출한다(설계된 동작).
        # 여기에 이름을 무조건 붙이면 근거 0회 출력이 '근거 있음' 으로 세탁된다.
        ctx.remember("artifact", text[:1000],
                     source_tool=(self.name if ctx.budget.tool_calls else None))
        # findings 를 같이 돌려주면 app 이 같은 문자열을 'finding' 으로 **또** 저장한다.
        # 실측: I-0005 는 같은 185자가 status_reason·artifact·finding·events.detail
        # 네 곳에 있었다. 결과물의 정본은 artifact 하나다.
        return AgentResult("completed", text[:500])
