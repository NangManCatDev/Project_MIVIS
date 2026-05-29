"""프롬프트 기반 BDI 오케스트레이터.

턴 루프(RAG-BDI 흐름도):
  input_refine → desire → intention → (단원 라우팅 → 지식 주입) → qa/quiz/progress → output_refine

오케스트레이터는 상태(Belief)와 노드 체이닝만 담당하고, 판단 로직은 prompts/*.txt 가 가진다.
지식은 KnowledgeStore 가 현재 단원 DETAIL + 이전 단원 SUMMARY(need_prev는 DETAIL)로 주입.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .knowledge import KnowledgeStore
from .nodes import Nodes
from .seed_bank import SeedBank
from .state import (
    BeliefState,
    DESIRE_DESCRIPTION,
    DESIRE_IRRELEVANT,
    DESIRE_PROGRESS,
    DESIRE_QUIZ,
    DESIRE_STUDY,
    INTENT_QUESTION,
    VALID_DESIRES,
)

logger = logging.getLogger(__name__)

_REDIRECT = "한국사 학습과 관련된 질문을 해주세요. 예: '고려 무신정권에 대해 알려줘', '3단원 퀴즈 내줘'."


def _as_int(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


class PromptBDIOrchestrator:
    def __init__(self, connector=None, knowledge: Optional[KnowledgeStore] = None):
        self._connector = connector
        self.knowledge = knowledge or KnowledgeStore()
        self.nodes = Nodes(self._get_connector())

    def _get_connector(self):
        if self._connector is None:
            from interface.llm_connector import LLMConnector
            self._connector = LLMConnector()
        return self._connector

    # ── 메인 턴 ─────────────────────────────────────────────────
    def process(self, user_input: str, history: str = "",
                belief: Optional[BeliefState] = None,
                pdf_context: Optional[str] = None) -> Dict[str, Any]:
        belief = belief or BeliefState()
        debug: Dict[str, Any] = {}
        use_pdf = bool(pdf_context)

        # 1. Input_Refiner
        r = self.nodes.run("input_refine", fallback={"refine_text": user_input},
                           HISTORY=history, INPUT=user_input)
        refined = (r.get("refine_text") or user_input).strip()
        debug["refined"] = refined

        # PDF 참조 토글 ON: 선택 PDF를 1차 근거로 QA. 한국사 무관 게이트 우회.
        if use_pdf:
            q = refined if refined != "Unrelated input." else user_input
            a = self.nodes.run("qa", fallback={"answer": "답변을 생성하지 못했습니다."},
                               KNOWLEDGE=pdf_context, HISTORY=history, QUESTION=q)
            debug["pdf"] = True
            return self._final(a.get("answer", ""), belief, DESIRE_STUDY, debug)

        if refined == "Unrelated input.":
            return self._final(_REDIRECT, belief, DESIRE_IRRELEVANT, debug, refine=False)

        # 2. Desire_Classifier
        d = self.nodes.run("desire", fallback={"desire": DESIRE_STUDY},
                          HISTORY=history, INPUT=refined)
        desire = d.get("desire") if d.get("desire") in VALID_DESIRES else DESIRE_STUDY
        debug["desire"] = desire
        debug["desire_reason"] = d.get("reason")
        if desire == DESIRE_IRRELEVANT:
            return self._final(_REDIRECT, belief, desire, debug, refine=False)

        # 3. Intention_Classifier
        it = self.nodes.run("intention", fallback={"intent": INTENT_QUESTION},
                           DESIRE=desire, DESCRIPTION=DESIRE_DESCRIPTION[desire], INPUT=refined)
        intent = it.get("intent") or INTENT_QUESTION
        debug["intent"] = intent

        # 4. check_progress 는 단원 불필요
        if desire == DESIRE_PROGRESS:
            return self._final(self._progress_text(belief), belief, desire, debug)

        # 5. 단원 라우팅(하이브리드) → 지식 주입
        unit_id, need_prev = self._route_unit(refined, history, belief)
        debug["unit_id"] = unit_id
        debug["need_prev"] = need_prev
        knowledge = self.knowledge.build_context(unit_id, need_prev)
        if not knowledge:
            msg = ("어떤 단원이나 주제를 다룰지 알려주시겠어요? "
                   "예: '3단원' 또는 '임진왜란'.\n\n" + self.knowledge.unit_list_text())
            return self._final(msg, belief, desire, debug, refine=False)
        belief.visit_unit(unit_id)

        # 6. 라우팅: 퀴즈 vs QA
        if desire == DESIRE_QUIZ and intent != INTENT_QUESTION:
            # 한 번에 3문제 생성(diag_quiz 배치). 실패 시 단문 quiz 1개로 폴백.
            r = self.nodes.run("diag_quiz", fallback={"questions": []},
                               KNOWLEDGE=knowledge, SEEDS="", COUNT=3, DIFFICULTY="기본")
            items = [x for x in (r.get("questions") or []) if isinstance(x, dict) and x.get("question")][:3]
            if not items:
                q = self.nodes.run("quiz", fallback={}, KNOWLEDGE=knowledge, QUESTION=refined)
                items = [q] if (q and q.get("question")) else []
            head = self._format_quiz(items[0]) if items else "문제를 생성하지 못했습니다."
            return self._final(head, belief, desire, debug, refine=False,
                               quiz_data=(items[0] if items else {}), quiz_list=items,
                               unit_id=unit_id, need_prev=need_prev)

        a = self.nodes.run("qa", fallback={"answer": "답변을 생성하지 못했습니다."},
                          KNOWLEDGE=knowledge, HISTORY=history, QUESTION=refined)
        return self._final(a.get("answer", ""), belief, desire, debug)

    # ── 주관식 채점(별도 상호작용) ───────────────────────────────
    def grade(self, question: str, model_answer: str, user_answer: str,
              unit_id: Optional[int] = None, need_prev: Optional[List[int]] = None) -> Dict[str, Any]:
        knowledge = self.knowledge.build_context(unit_id, need_prev) if unit_id else ""
        return self.nodes.run("grade",
                              fallback={"score": 0.0, "is_correct": False, "feedback": "채점에 실패했습니다."},
                              KNOWLEDGE=knowledge, QUESTION=question,
                              MODEL_ANSWER=model_answer, USER_ANSWER=user_answer)

    # ── 오답 3단계 에스컬레이션 (우선순위 2) ─────────────────────
    def escalate(self, stage: int, question: str, model_answer: str,
                 user_answer: str, unit_id: Optional[int] = None) -> Dict[str, Any]:
        """오답 시 단계별 유도. stage 1=힌트, 2=유도질문, 3=직접설명.
        stage 1·2 는 정답을 노출하지 않는다(프롬프트가 보장)."""
        knowledge = self.knowledge.build_context(unit_id) if unit_id else ""
        fb = {1: "조금만 더 생각해볼까? 핵심 인물이나 시기를 떠올려봐.",
              2: "비슷한 사건이 그 전후로 있었지? 그것과 연결해보면?",
              3: f"정답은 다음과 같아: {model_answer}"}
        return self.nodes.run("escalate", fallback={"message": fb.get(stage, fb[3])},
                              STAGE=str(stage), QUESTION=question,
                              MODEL_ANSWER=model_answer, USER_ANSWER=user_answer,
                              KNOWLEDGE=knowledge)

    # ── AI 선제 발화 — 세션 진입 (우선순위 2) ────────────────────
    def proactive_opener(self, belief: BeliefState) -> Dict[str, Any]:
        """세션 진입 직후 약점·목표 기반 선제 발화. Intention 을 명시한다."""
        weak = ", ".join(f"{u}단원 {self.knowledge.unit_name(u)}" for u in belief.weak_units)
        nxt = (belief.weak_units[0] if belief.weak_units
               else next((u for u in range(1, 8) if u not in belief.units_visited), 1))
        fb_msg = (f"{nxt}단원 {self.knowledge.unit_name(nxt)}부터 가볍게 점검해볼까? "
                  "'퀴즈 내줘'라고 하면 바로 시작할게.")
        return self.nodes.run("proactive_opener", fallback={"message": fb_msg, "suggested_unit": nxt},
                              DIAGNOSED=str(belief.diagnosed),
                              TARGET_GRADE=str(belief.target_grade or ""),
                              WEAK_UNITS=weak or "아직 약점 데이터 없음",
                              NEXT_UNIT=f"{nxt}단원 {self.knowledge.unit_name(nxt)}",
                              UNIT_LIST=self.knowledge.unit_list_text())

    # ── 단원 포커스 진입 안내 (우선순위 3) ───────────────────────
    def unit_focus_message(self, belief: BeliefState, unit_id: int) -> Dict[str, Any]:
        """단원 사이드바에서 단원 선택 시, 해당 단원 진입 안내 + Belief 기반 시작점."""
        name = self.knowledge.unit_name(unit_id)
        u = self.knowledge.units.get(unit_id)
        summary = (u.summary[:600] if (u and u.summary) else "")
        mastery = belief.unit_mastery.get(unit_id)
        fb = f"{unit_id}단원 {name} 시작하자. 핵심 개념부터 짚고 퀴즈로 점검할게. 틀려도 괜찮아."
        return self.nodes.run("unit_focus", fallback={"message": fb},
                              UNIT_ID=str(unit_id), UNIT_NAME=name,
                              KNOWLEDGE_SUMMARY=summary,
                              MASTERY=("%.0f" % mastery if mastery is not None else "미측정"),
                              DIAGNOSED=str(belief.diagnosed),
                              TARGET_GRADE=str(belief.target_grade or ""))

    # ── 진단평가 문항 생성(콜드스타트) ───────────────────────────
    def generate_diagnostic(self, distribution: Dict[int, int], level: str = "simhwa",
                            seed_bank: Optional[SeedBank] = None) -> List[Dict[str, Any]]:
        """단원별 분배에 따라 진단 문항을 생성. 시드(기출)가 있으면 few-shot 으로,
        없으면 단원 지식만으로 생성(우아한 degrade). 각 문항에 unit_id/idx 태깅."""
        seed_bank = seed_bank if seed_bank is not None else SeedBank()
        difficulty = "심화" if level == "simhwa" else "기본"
        collected: List[Dict[str, Any]] = []
        for uid in sorted(distribution):
            count = int(distribution[uid])
            if count <= 0:
                continue
            knowledge = self.knowledge.build_context(uid)
            if not knowledge:
                logger.warning("진단 생성: %s단원 지식 없음 — 건너뜀", uid)
                continue
            seeds_text = SeedBank.format_fewshot(seed_bank.sample(uid, 5))
            r = self.nodes.run("diag_quiz", fallback={"questions": []},
                               KNOWLEDGE=knowledge, SEEDS=seeds_text,
                               COUNT=count, DIFFICULTY=difficulty)
            unit_items = [q for q in (r.get("questions") or [])
                          if isinstance(q, dict) and q.get("question")][:count]
            # 부족분은 quiz.txt 단문 생성으로 top-up
            tries = 0
            while len(unit_items) < count and tries < count:
                tries += 1
                tq = self.nodes.run("quiz", fallback={},
                                    KNOWLEDGE=knowledge, QUESTION=f"{difficulty} 난이도 객관식 문제")
                if tq and tq.get("question"):
                    unit_items.append(tq)
            for q in unit_items:
                item = dict(q)
                item["unit_id"] = uid
                collected.append(item)
        for i, item in enumerate(collected):
            item["idx"] = i
        return collected

    # ── 내부 헬퍼 ────────────────────────────────────────────────
    def _route_unit(self, refined: str, history: str,
                    belief: BeliefState) -> tuple[Optional[int], List[int]]:
        # 결정론적 선판정
        uid = self.knowledge.detect_unit(refined)
        if uid:
            return uid, []
        # LLM 라우터 폴백
        r = self.nodes.run("unit_router", fallback={},
                          UNIT_LIST=self.knowledge.unit_list_text(), HISTORY=history,
                          CURRENT_UNIT=belief.current_unit or "", INPUT=refined)
        ruid = _as_int(r.get("unit_id"))
        need_prev = [n for n in (_as_int(x) for x in (r.get("need_prev") or [])) if n is not None]
        if ruid in self.knowledge.units:
            return ruid, [p for p in need_prev if p < ruid]
        # Belief 폴백
        return belief.current_unit, []

    def _final(self, raw: str, belief: BeliefState, desire: str, debug: Dict[str, Any],
               refine: bool = True, **extra: Any) -> Dict[str, Any]:
        final = raw
        if refine and raw:
            o = self.nodes.run("output_refine", fallback={"refine_text": raw}, RAW_OUTPUT=raw)
            final = o.get("refine_text") or raw
        res: Dict[str, Any] = {
            "success": True,
            "final_answer": final,
            "desire": desire,
            "current_unit": belief.current_unit,
            "debug": debug,
        }
        res.update(extra)
        return res

    def _format_quiz(self, q: Dict[str, Any]) -> str:
        if not q or not q.get("question"):
            return "문제를 생성하지 못했습니다. 다시 시도해주세요."
        lines = [f"문제: {q['question']}"]
        for opt in (q.get("options") or []):
            lines.append(str(opt))
        if q.get("type") == "subjective":
            lines.append(f"\n(모범답안) {q.get('answer', '')}")
        else:
            lines.append(f"\n정답: {q.get('answer', '')}")
        if q.get("explanation"):
            lines.append(f"해설: {q['explanation']}")
        return "\n".join(lines)

    def _progress_text(self, belief: BeliefState) -> str:
        if not belief.units_visited:
            return ("아직 학습 기록이 없습니다. 1단원부터 시작해볼까요? "
                    "'1단원 알려줘' 라고 해보세요.\n\n" + self.knowledge.unit_list_text())
        visited = ", ".join(f"{u}단원" for u in belief.units_visited)
        txt = f"지금까지 학습한 단원: {visited}.\n"
        if belief.weak_units:
            txt += "취약 단원: " + ", ".join(f"{u}단원" for u in belief.weak_units) + " — 복습을 권장합니다.\n"
        nxt = next((u for u in range(1, 8) if u not in belief.units_visited), None)
        if nxt:
            txt += f"다음 추천: {nxt}단원 {self.knowledge.unit_name(nxt)}."
        return txt


# ── CLI 테스트 (python -m prompt_bdi.orchestrator) ───────────────
def _cli() -> None:
    import sys
    logging.basicConfig(level=logging.WARNING)
    orch = PromptBDIOrchestrator()
    belief = BeliefState()
    print("🎓 프롬프트 BDI 한국사 튜터 (종료: quit)")
    while True:
        try:
            msg = input("\n[나] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if msg.lower() in ("quit", "exit", "종료"):
            break
        if not msg:
            continue
        res = orch.process(msg, belief=belief)
        print(f"\n[튜터] {res['final_answer']}")
        print(f"  · desire={res['desire']} unit={res.get('current_unit')} debug={res['debug']}")


if __name__ == "__main__":
    _cli()
