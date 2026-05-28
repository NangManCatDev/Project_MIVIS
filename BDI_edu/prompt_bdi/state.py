"""BDI 상태 정의 — Desire/Intention 상수와 학습자 Belief.

Desire = 학생이 현재 원하는 것(프로세스). 각 desire는 description(상황 서술)을 가지며
intention 분류 프롬프트에 주입된다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

# ── Desire 카테고리 ──────────────────────────────────────────────
DESIRE_STUDY = "study_unit"        # 단원 내용 학습/질문
DESIRE_QUIZ = "take_quiz"          # 단원 문제 풀이
DESIRE_PROGRESS = "check_progress" # 학습 현황/가이드
DESIRE_IRRELEVANT = "irrelevant"   # 한국사 무관

VALID_DESIRES = (DESIRE_STUDY, DESIRE_QUIZ, DESIRE_PROGRESS, DESIRE_IRRELEVANT)

# desire → 상황 서술(intention 프롬프트의 {description}에 주입)
DESIRE_DESCRIPTION = {
    DESIRE_STUDY: "학생이 특정 단원의 한국사 내용을 배우거나 그에 대해 질문하는 상황",
    DESIRE_QUIZ: "학생이 특정 단원에 대한 문제 풀이/실력 점검을 원하는 상황",
    DESIRE_PROGRESS: "학생이 자신의 학습 현황, 취약 단원, 다음 학습 방향을 확인하려는 상황",
    DESIRE_IRRELEVANT: "한국사 학습과 무관한 입력",
}

# ── Intention 카테고리 ───────────────────────────────────────────
INTENT_QUESTION = "question"   # 한국사 질문 → QA
INTENT_CORRECT = "correct"     # 현재 desire 상황에 부합하는 행동
INTENT_INCORRECT = "incorrect" # 부합하지 않음

VALID_INTENTS = (INTENT_QUESTION, INTENT_CORRECT, INTENT_INCORRECT)


@dataclass
class BeliefState:
    """학습자에 대한 누적 믿음(세션 단위). 단원 라우팅의 폴백과 진도 추적에 사용."""

    current_unit: Optional[int] = None      # 마지막으로 다룬 단원
    units_visited: List[int] = field(default_factory=list)
    last_topic: Optional[str] = None
    # 외부(학생 DB)에서 주입되는 진도 요약 — check_progress/라우팅 힌트용
    weak_units: List[int] = field(default_factory=list)
    # ── 진단/목표 영속 필드(우선순위 1) ──────────────────────────────
    target_grade: Optional[int] = None              # Desire: 목표 한능검 급수 1~6
    exam_date: Optional[str] = None                 # Desire: 시험일 ISO date(선택)
    unit_mastery: Dict[int, float] = field(default_factory=dict)  # 진단 산출 단원 숙련도 0~100
    misconceptions: List[str] = field(default_factory=list)       # 오개념 태그/요약
    diagnosed: bool = False                          # 진단 완료 여부(콜드스타트 게이트)

    def visit_unit(self, unit_id: Optional[int]) -> None:
        if unit_id is None:
            return
        self.current_unit = unit_id
        if unit_id not in self.units_visited:
            self.units_visited.append(unit_id)
