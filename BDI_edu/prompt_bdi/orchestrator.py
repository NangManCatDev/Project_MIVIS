"""프롬프트 기반 BDI 오케스트레이터.

턴 루프(RAG-BDI 흐름도):
  input_refine → desire → intention → (단원 라우팅 → 지식 주입) → qa/quiz/progress → output_refine

오케스트레이터는 상태(Belief)와 노드 체이닝만 담당하고, 판단 로직은 prompts/*.txt 가 가진다.
지식은 KnowledgeStore 가 현재 단원 DETAIL + 이전 단원 SUMMARY(need_prev는 DETAIL)로 주입.
"""

from __future__ import annotations

import logging
from datetime import date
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

# Overview Agent 빠른 액션 — 단원 무관 전역 의도(띄어쓰기 무시 부분일치)
_OVERVIEW_NS = (
    ("학습계획", "plan"), ("로드맵", "plan"),
    ("종합문제", "quiz_all"), ("종합퀴즈", "quiz_all"),
    ("단원연결", "links"), ("단원간연결", "links"), ("흐름분석", "links"),
    ("전체개념", "concepts"), ("전반적인개념", "concepts"), ("개념정리", "concepts"),
)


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
                pdf_context: Optional[str] = None,
                force_unit_id: Optional[int] = None) -> Dict[str, Any]:
        belief = belief or BeliefState()
        debug: Dict[str, Any] = {}

        # 0. 오버뷰(전체) 빠른 액션 — 단원 무관, 학습자 데이터 기반 전용 처리
        ov = self._detect_overview(user_input)
        if ov:
            return self.overview(ov, belief)

        use_pdf = bool(pdf_context)

        # 1. Input_Refiner
        r = self.nodes.run("input_refine", fallback={"refine_text": user_input},
                           HISTORY=history, INPUT=user_input)
        refined = (r.get("refine_text") or user_input).strip()
        debug["refined"] = refined

        # PDF 참조 토글 ON: 선택 PDF/교재 슬라이스를 1차 근거로 QA. 한국사 무관 게이트 우회.
        # PDF 청크는 qa.txt 의 엄격한 '단원 범위' 룰과 안 맞아 거부 답변이 잘 나오므로
        # PDF 전용 프롬프트(qa_pdf.txt) 를 사용한다.
        if use_pdf:
            q = refined if refined != "Unrelated input." else user_input
            a = self.nodes.run("qa_pdf", fallback={"answer": "답변을 생성하지 못했습니다."},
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

        # 5. 단원 라우팅: /unit/{id} 같은 강제 컨텍스트가 있으면 라우터 우회.
        if force_unit_id and force_unit_id in self.knowledge.units:
            unit_id, need_prev = force_unit_id, []
        else:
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

    # ── 학습 도구: 개념 카드 / 마인드맵 ──────────────────────────
    def concept_cards(self, unit_id: int) -> Dict[str, Any]:
        """단원 지식으로 플래시카드(front/back) 생성."""
        name = self.knowledge.unit_name(unit_id)
        knowledge = self.knowledge.build_context(unit_id)
        r = self.nodes.run("concept_cards", fallback={"cards": []},
                           UNIT_ID=str(unit_id), UNIT_NAME=name, KNOWLEDGE=knowledge)
        cards = []
        for c in (r.get("cards") or []):
            if isinstance(c, dict) and str(c.get("front") or "").strip():
                cards.append({"front": str(c.get("front")).strip(),
                              "back": str(c.get("back") or "").strip()})
        return {"unit_id": unit_id, "unit_name": name, "cards": cards}

    def mindmap(self, unit_id: int) -> Dict[str, Any]:
        """단원 지식으로 마인드맵 구조(root + branches[label,children]) 생성."""
        name = self.knowledge.unit_name(unit_id)
        knowledge = self.knowledge.build_context(unit_id)
        r = self.nodes.run("mindmap", fallback={"root": name, "branches": []},
                           UNIT_ID=str(unit_id), UNIT_NAME=name, KNOWLEDGE=knowledge)
        branches = []
        for b in (r.get("branches") or []):
            if not isinstance(b, dict):
                continue
            label = str(b.get("label") or "").strip()
            if not label:
                continue
            children = [str(x).strip() for x in (b.get("children") or []) if str(x).strip()]
            branches.append({"label": label, "children": children[:6]})
        root = str(r.get("root") or name).strip() or name
        return {"unit_id": unit_id, "unit_name": name, "root": root, "branches": branches[:6]}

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

    # ── 오버뷰(전체) 빠른 액션 ───────────────────────────────────
    def _detect_overview(self, text: str) -> Optional[str]:
        t = (text or "").replace(" ", "")
        for key, kind in _OVERVIEW_NS:
            if key in t:
                return kind
        return None

    @staticmethod
    def _dday(exam_date: Optional[str]) -> Optional[int]:
        if not exam_date:
            return None
        try:
            y, m, d = (int(x) for x in str(exam_date).split("-")[:3])
            return (date(y, m, d) - date.today()).days
        except (ValueError, TypeError):
            return None

    def _profile_text(self, belief: BeliefState) -> str:
        lines = [
            f"- 진단 완료: {'예' if belief.diagnosed else '아니오'}",
            f"- 목표 급수: {str(belief.target_grade) + '급' if belief.target_grade else '미설정'}",
        ]
        if belief.exam_date:
            dd = self._dday(belief.exam_date)
            lines.append(f"- 시험일: {belief.exam_date}" + (f" (D-{dd})" if dd is not None and dd >= 0 else ""))
        else:
            lines.append("- 시험일: 미설정")
        mast = []
        for uid in sorted(self.knowledge.units):
            m = belief.unit_mastery.get(uid)
            tag = f"{m:.0f}%" if m is not None else "미측정"
            weak = " (취약)" if uid in (belief.weak_units or []) else ""
            mast.append(f"  {uid}단원 {self.knowledge.unit_name(uid)}: {tag}{weak}")
        lines.append("- 단원별 숙련도:\n" + "\n".join(mast))
        if belief.weak_units:
            lines.append("- 취약 단원: " + ", ".join(f"{u}단원 {self.knowledge.unit_name(u)}" for u in belief.weak_units))
        if belief.units_visited:
            lines.append("- 학습한 단원: " + ", ".join(f"{u}단원" for u in belief.units_visited))
        if belief.misconceptions:
            lines.append("- 오개념: " + "; ".join(belief.misconceptions[:8]))
        return "\n".join(lines)

    def overview(self, kind: str, belief: BeliefState) -> Dict[str, Any]:
        debug = {"overview": kind}
        if kind == "quiz_all":
            return self._comprehensive_quiz(belief, debug)
        if kind == "plan":
            return self._study_plan(belief, debug)
        profile = self._profile_text(belief)
        if kind == "concepts":
            a = self.nodes.run("overview_concepts", fallback={"answer": ""},
                               KNOWLEDGE=self.knowledge.summaries_text(), PROFILE=profile)
        else:  # links
            a = self.nodes.run("unit_links", fallback={"answer": ""},
                               KNOWLEDGE=self.knowledge.summaries_text(), PROFILE=profile)
        ans = (a.get("answer") or "").strip() or self._overview_fallback(kind, belief)
        return self._final(ans, belief, DESIRE_PROGRESS, debug, refine=False)

    # ── 학습 로드맵: 단원별 전담 에이전트가 각자 채워 조립 ────────────
    def _study_plan(self, belief: BeliefState, debug: Dict[str, Any]) -> Dict[str, Any]:
        units = sorted(self.knowledge.units)
        debug["plan_units"] = units
        parts = [self._plan_header(belief, units)]
        for uid in units:
            parts.append(self._plan_unit_segment(uid, belief))
        parts.append(self._plan_footer(belief, units))
        return self._final("\n\n".join(parts), belief, DESIRE_PROGRESS, debug, refine=False)

    def _plan_header(self, belief: BeliefState, units: List[int]) -> str:
        tg = f"{belief.target_grade}급" if belief.target_grade else "미설정"
        dd = self._dday(belief.exam_date)
        L = ["# 맞춤 학습 로드맵"]
        if belief.exam_date and dd is not None and dd >= 0:
            L.append(f"**목표 {tg} · 시험일 {belief.exam_date} (D-{dd}, 약 {max(1, dd // 7)}주)**")
        else:
            L.append(f"**목표 {tg}**")
        weak = [u for u in units if u in (belief.weak_units or [])]
        if weak:
            order = ", ".join(f"{u}단원 {self.knowledge.unit_name(u)}" for u in weak)
            L.append(f"> 🔺 우선순위(취약 먼저): {order} — 이 단원들에 시간을 더 배분하세요.")
        if not belief.diagnosed:
            L.append("> 아직 진단평가 전이에요. 진단을 먼저 보면 약점이 정확해져 계획이 더 정밀해집니다.")
        return "\n\n".join(L)

    def _plan_unit_segment(self, uid: int, belief: BeliefState) -> str:
        name = self.knowledge.unit_name(uid)
        m = belief.unit_mastery.get(uid)
        weak = uid in (belief.weak_units or [])
        visited = uid in (belief.units_visited or [])
        misc = [x for x in (belief.misconceptions or []) if f"{uid}단원" in x]
        knowledge = self.knowledge.build_context(uid)
        a = self.nodes.run(
            "plan_unit", fallback={"answer": ""},
            UNIT_ID=uid, UNIT_NAME=name,
            MASTERY=(f"{m:.0f}%" if m is not None else "미측정"),
            WEAK=("예(집중 필요)" if weak else "아니오"),
            VISITED=("학습함" if visited else "아직 안 함"),
            MISCONCEPTIONS=("; ".join(misc) if misc else "특이사항 없음"),
            TARGET_GRADE=(f"{belief.target_grade}급" if belief.target_grade else "미설정"),
            KNOWLEDGE=knowledge,
        )
        body = (a.get("answer") or "").strip() or self._plan_unit_fallback(uid, weak)
        badge = f" · 숙련도 {m:.0f}%" if m is not None else " · 미측정"
        flag = " ⚠️ 집중" if weak else ""
        return f"## {uid}단원 {name}{badge}{flag}\n{body}"

    def _plan_footer(self, belief: BeliefState, units: List[int]) -> str:
        weak = [u for u in units if u in (belief.weak_units or [])]
        unvisited = [u for u in units if u not in (belief.units_visited or [])]
        first = (weak or unvisited or units)[0]
        nm = self.knowledge.unit_name(first)
        return (f"## ✅ 오늘 당장 할 일\n- **{first}단원 {nm}** 핵심 개념부터 보고, "
                "바로 '퀴즈 내줘'로 점검하세요.")

    def _plan_unit_fallback(self, uid: int, weak: bool) -> str:
        pace = "기초 개념부터 차근차근" if weak else "핵심만 빠르게 복습"
        return (f"- 집중 주제: {uid}단원 핵심 개념\n"
                f"- 학습 순서: 개념 학습 → 퀴즈 점검 ({pace})\n"
                "- 점검: 객관식 5문항")

    def _comprehensive_quiz(self, belief: BeliefState, debug: Dict[str, Any]) -> Dict[str, Any]:
        """종합 퀴즈 3문제 — 문항마다 출제 단원(unit_id)을 붙인다.

        예전엔 최대 세 단원의 지식을 한데 넣고 3문제를 한 번에 받아, 어느 문제가 어느 단원인지 몰랐다. 그래서
        targets[0] 을 current_unit 으로 방문 처리하고 모든 문항에 그 단원을 붙여, 채점·진도가 전부 첫 단원으로
        들어갔다(감사). 이제 단원마다 따로(동시에) 만들어 그 단원을 붙인다."""
        targets = list(belief.weak_units) or list(belief.units_visited) or sorted(self.knowledge.units)
        targets = [u for u in targets if u in self.knowledge.units][:3]
        diff = "심화" if (belief.target_grade and belief.target_grade <= 3) else "기본"
        total = 3
        # 3문제를 단원 수만큼 나눈다(1단원 → 3, 2단원 → 2·1, 3단원 → 1·1·1)
        counts = [total // len(targets) + (1 if i < total % len(targets) else 0)
                  for i in range(len(targets))] if targets else []

        def _for_unit(uid: int, count: int) -> List[Dict[str, Any]]:
            k = self.knowledge.build_context(uid)
            if not k or count <= 0:
                return []
            r = self.nodes.run("diag_quiz", fallback={"questions": []},
                               KNOWLEDGE=k, SEEDS="", COUNT=count, DIFFICULTY=diff)
            got = [x for x in (r.get("questions") or []) if isinstance(x, dict) and x.get("question")][:count]
            tries = 0
            while len(got) < count and tries < count:   # 부족분은 단문 quiz 로
                tries += 1
                q = self.nodes.run("quiz", fallback={}, KNOWLEDGE=k, QUESTION="종합 점검 문제")
                if q and q.get("question"):
                    got.append(q)
            out = []
            for q in got:
                item = dict(q)
                item["unit_id"] = uid
                out.append(item)
            return out

        items: List[Dict[str, Any]] = []
        if targets:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=len(targets)) as ex:
                for part in ex.map(_for_unit, targets, counts):
                    items.extend(part)
        if not items:
            # 단원 지식을 하나도 못 쓸 때만 전체 요약으로 — 이 문항들은 단원을 모른다(채점은 되나 진도엔 안 들어간다).
            r = self.nodes.run("diag_quiz", fallback={"questions": []},
                               KNOWLEDGE=self.knowledge.summaries_text(), SEEDS="", COUNT=total, DIFFICULTY=diff)
            items = [x for x in (r.get("questions") or []) if isinstance(x, dict) and x.get("question")][:total]
        debug["quiz_units"] = [q.get("unit_id") for q in items]
        head = self._format_quiz(items[0]) if items else "문제를 생성하지 못했습니다. 잠시 후 다시 시도해주세요."
        return self._final(head, belief, DESIRE_QUIZ, debug, refine=False,
                           quiz_data=(items[0] if items else {}), quiz_list=items)

    def _overview_fallback(self, kind: str, belief: BeliefState) -> str:
        weak = ", ".join(f"{u}단원 {self.knowledge.unit_name(u)}" for u in (belief.weak_units or [])) or "없음(진단평가를 먼저 권장)"
        if kind == "plan":
            return ("맞춤 계획을 불러오지 못했어요. 우선 취약 단원부터 '개념 설명 → 퀴즈' 순으로 점검해보세요.\n"
                    f"취약 단원: {weak}")
        if kind == "concepts":
            return "전체 개념 정리를 불러오지 못했어요. 잠시 후 다시 시도해주세요.\n\n" + self.knowledge.unit_list_text()
        if kind == "links":
            return "단원 연결 분석을 불러오지 못했어요. 잠시 후 다시 시도해주세요."
        return "잠시 후 다시 시도해주세요."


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
