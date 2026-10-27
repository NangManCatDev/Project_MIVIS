"""main/bdi/policy.py — 재숙고 규칙 (설계서 §9). **순수 함수다.**

LLM 도 DB 도 스레드도 모른다. import 하지도 않는다. 이 제약이 설계의 핵심이다 —
"의도를 계속 붙들 것인가" 는 **매 턴** 물어야 하는 질문이고, 그것이 LLM 콜이면
대화 한 턴에 붙는 고정비가 되어 결국 꺼진다.

**재숙고와 재계획은 다른 것이다**(§9.1).
  - 재숙고(붙들 것인가) = 여기. 규칙만, 비용 0, 매 턴.
  - 재계획(계획을 바꿀 것인가) = LLM. 여기가 `NEEDS_REPLAN` 을 낼 때만.
    게다가 대부분은 LLM 조차 필요 없다 — 사용자가 "그거 말고 X" 라고 말한 바로 그 턴에
    모델이 `update_intention` 을 부르면 끝이다(§9.5).

**한국어에서 실제로 작동해야 한다**(ORC-309). 문자 bigram Jaccard 는 조사·어미 변화에
무너진다 — *"논문을"* vs *"논문은"* 은 3자 단어에서 겹침의 절반을 잃는다. 그래서
조사·어미를 떼고 **토큰 집합**으로 비교한다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

__all__ = [
    "HI", "LO", "MISS_LIMIT", "BELIEF_GOAL_FLOOR",
    "TurnContext", "Decision",
    "normalize_ko", "topic_overlap", "should_reconsider", "should_resume",
    "has_resume_pattern", "pick_resume_target", "evaluate_done_signals",
]

# ── 임계값 (ORC-310) ─────────────────────────────────────────────────────────
# `main/bdi/hilo_holdout.json` 40턴을 튜닝 21 / 검증 19 로 나눠 정했다.
# 재현: `python tools/tune_hilo.py`
#
# 튜닝셋에서 최적 비용을 내는 평탄구간이 넓게 나왔다 — HI ∈ [0.20, 0.30],
# LO ∈ [0.05, 0.12]. 그 안에서:
#   · LO 는 **구간 가운데**로. 검증셋의 관련 발화 최솟값이 0.125, 무관 발화는 전부
#     0.000 이었다. 경계에 붙이면 실사용 문장 하나에 판정이 뒤집힌다.
#   · HI 는 구간 **아래끝**으로. 높이면 명백히 관련된 발화까지 '판단 보류' 로 떨어져
#     miss 카운터가 주제만으로는 영영 리셋되지 않는다.
#
# ⚠ **이 값은 여전히 잠정이다. 두 가지 이유로.**
#   1. 검증셋이 한 번 태워졌다. 첫 실행에서 오탐 2로 실패했고, 그 실패가 가리킨
#      정규화 결함 둘(복수 '들' 미절단, 파생어 "비교표"≠"비교")을 고친 뒤 통과했다.
#      즉 지금의 통과는 **검증셋을 보고 난 뒤의 통과**다.
#   2. 이 40턴은 실제 사용 로그가 아니라 손으로 쓴 합성 문장이다.
#   실로그가 모이면 새 홀드아웃으로 §22 Phase 3 종료조건 7 을 다시 돌릴 것.
HI = 0.20           # 이 이상이면 "이번 턴은 이 의도와 관련 있다"
LO = 0.10           # 이 미만이어야 '무관' 으로 센다
MISS_LIMIT = 3      # 연속 무관 턴이 이만큼 쌓이면 물러난다
BELIEF_GOAL_FLOOR = 0.6   # belief 의 goal 집합이 이보다 덜 닮으면 "바뀌었다"

# ── 어휘 ─────────────────────────────────────────────────────────────────────
# 신호 1 — **중단**. "사용자가 명시적으로 그만두게 했다"(§6.3 dropped) 만 여기 온다.
#
# ⚠ 설계서 §9.2 는 `FollowupAnalyzer.termination_keywords` 를 통째로 재사용하라고
#   적혀 있으나 **그대로 하면 안 된다.** 그 목록에는 "됐어"·"고마워"·"알겠어" 처럼
#   **만족**을 뜻하는 말이 섞여 있다. 만족은 중단이 아니라 완료다 — 그것을 drop 으로
#   세면 (a) 성공한 작업이 '사용자가 취소함' 으로 기록되고 (b) §15.3 의
#   "완료율 / drop 사유 분포" 지표가 통째로 오염된다.
#   만족 케이스는 §8.1 대로 모델의 `finish_intention` 이 닫고, 그마저 없으면
#   §8.2 의 강등(suspend)이 회수한다. 여기서 가로챌 이유가 없다.
ABORT_WORDS = ("그만", "그만해", "그만하자", "취소", "필요없어", "필요없습니다",
               "안해도돼", "안해도됩니다", "됐고", "관두자", "관둬", "중단")

# 중단어가 들어 있어도 취소가 **아닌** 문장. "그만두지 말고 계속해" 같은 것.
ABORT_NEGATORS = ("말고", "말구", "계속", "아니", "하지마", "그대로")

# 중단 발화에서 중단어를 뗀 뒤 남아도 '무엇을' 이 되지 않는 말 — 지시어·어미·군말.
# 이것까지 떼고 아무것도 안 남으면 그 중단은 **지금 하는 작업**을 가리킨다("그만", "그 작업 취소해").
# 뭔가 남으면("음악 그만 틀어", "알람 취소해줘") 다른 대상이다 — 그 말이 작업 목표와 겹칠 때만
# 그 작업의 중단으로 본다. 예전엔 부분문자열 하나로 그 대화의 진행 중 작업을 전부 지웠고,
# dropped 는 되돌릴 수 없다(감사).
ABORT_FILLERS = ("하던거", "하던것", "그작업", "이작업", "작업", "그거", "그것", "이거", "이것",
                 # 어미 — 반말·존댓말·명령·부탁(존댓말 "그만하세요"가 남은 '하세요'를 대상어로 봐 안 멈췄다)
                 "하십시오", "하세요", "해주세요", "주세요", "두세요", "세요", "하라고", "라고", "하라",
                 "해줄래", "줄래", "해줘", "해라", "할게요", "할게", "할래", "하자", "됐어요", "됐어", "됐다",
                 "해요", "둬요", "줘요", "두자", "둬", "줘", "해", "요", "어", "야",
                 # 군말
                 "이제", "그냥", "모두", "전부", "제발", "당장", "얼른", "빨리", "그만좀", "다", "좀", "아", "아니")

# 신호 2 — **전환**. 이 목록은 FollowupAnalyzer 에 하나도 없어 여기서 새로 정의한다.
SWITCH_WORDS = ("그거말고", "그건말고", "그말고", "대신", "말고", "바꿔", "바꿔서",
                "다른걸로", "다른거로", "부터먼저", "먼저", "수정해", "변경해")

# ORC-312 경로 2 — 재개 발화 패턴.
RESUME_WORDS = ("아까", "그거계속", "계속하자", "계속해", "이어서", "이어서하자",
                "다시하자", "다시해", "그작업", "하던거", "하던것")

_PUNCT = re.compile(r"[^0-9A-Za-z가-힣\s]+")
_SPACE = re.compile(r"\s+")

# 어절 끝에서 떼는 조사·어미. **긴 것부터** 시도한다 — "에서" 를 "에" 로 먼저 잘라내면
# "에서" 가 남는 일이 없어야 한다.
_SUFFIXES = tuple(sorted((
    # 조사
    "은", "는", "이", "가", "을", "를", "에", "에서", "으로", "로", "와", "과", "의",
    "도", "만", "까지", "부터", "에게", "한테", "보다", "처럼", "마다", "라도", "이나", "나",
    # 어미 — 하다/되다 두 계열. 되다 계열이 없으면 "비교됐나" 가 "비교" 로 줄지 않아
    # 같은 주제를 말하는 문장이 서로 안 닮은 것으로 나온다.
    "했", "하는", "한", "할", "해", "합니다", "했습니다", "입니다", "이다", "예요", "에요",
    "됐", "되", "된", "되는", "돼", "됩니다", "었", "았", "였",
    # 복수. "동네들" 이 "동네" 와 안 닮은 것으로 나오던 것을 고친다.
    "들",
), key=len, reverse=True))

# 한 어절에서 접미사를 몇 번까지 떼는가. 한국어는 조사·어미가 겹쳐 붙는다 —
# "비교됐나" = 비교 + 됐 + 나, "학교에서는" = 학교 + 에서 + 는.
# 한 번만 떼면 그 겹침을 못 넘어 같은 단어가 다른 토큰이 된다.
_MAX_STRIPS = 4


def normalize_ko(text: str) -> Set[str]:
    """ORC-309 — 문장을 비교 가능한 토큰 집합으로.

    1. 문장부호 제거 → 2. 어절 끝 조사·어미 절단 → 3. 2자 미만 버림 → 집합.

    **줄기가 2자 미만이 되면 자르지 않는다.** 안 그러면 `의도` 가 `의` 로 뭉개져
    사라진다(끝의 `도` 가 조사 목록에 있다). 자른 결과가 원래 단어보다 정보가 적으면
    자르지 않는 게 맞다.
    """
    if not text:
        return set()
    cleaned = _PUNCT.sub(" ", str(text))
    out: Set[str] = set()
    for word in _SPACE.split(cleaned):
        w = word.strip().lower()
        if not w:
            continue
        for _ in range(_MAX_STRIPS):
            for suf in _SUFFIXES:
                if w.endswith(suf) and len(w) - len(suf) >= 2:
                    w = w[: -len(suf)]
                    break
            else:
                break                      # 더 뗄 것이 없다
        if len(w) >= 2:
            out.add(w)
    return out


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return round(inter / union, 4) if union else 0.0


def _soft_pairs(a: Set[str], b: Set[str]) -> int:
    """포함 관계까지 인정해 짝지어지는 토큰 수. 한 토큰은 한 번만 쓰인다.

    **왜 정확 일치로는 부족한가.** 한국어는 합성·파생이 매우 흔하다 —
    *"비교"* 라는 목표에 대해 사용자는 *"비교표"* 라고 쓰고, *"발표 자료"* 는
    *"발표자료"* 가 된다. 토큰 집합 정확 일치는 이 둘을 **완전한 남남**으로 본다.
    실제로 검증셋에서 명백히 관련된 발화가 overlap 0.000 을 받았다.

    그래서 한쪽이 다른 쪽을 포함하면(둘 다 2자 이상) 짝으로 센다. 2자 제한이 없으면
    한 글자가 아무 데나 걸려 전부 닮은 것이 된다.
    """
    used, n = set(), 0
    for x in sorted(a, key=len, reverse=True):          # 긴 토큰부터 짝을 찾는다
        for y in b:
            if y in used:
                continue
            if x == y or (len(x) >= 2 and len(y) >= 2 and (x in y or y in x)):
                used.add(y)
                n += 1
                break
    return n


def topic_overlap(message: str, goal: str) -> float:
    """이번 발화와 목표가 얼마나 같은 것을 말하는가. 0.0 ~ 1.0.

    정확 일치가 아니라 포함 관계까지 인정하는 Jaccard 다(`_soft_pairs`).
    """
    a, b = normalize_ko(message), normalize_ko(goal)
    if not a or not b:
        return 0.0
    m = _soft_pairs(a, b)
    denom = len(a) + len(b) - m
    return round(m / denom, 4) if denom else 0.0


def _abort_targets(squashed: str, raw: str, goal: str) -> bool:
    """중단 발화가 이 작업을 가리키는가 — 대상 없이 그만이거나, 남은 말이 목표와 겹치면."""
    rest = squashed
    for w in sorted(ABORT_WORDS + ABORT_FILLERS, key=len, reverse=True):
        rest = rest.replace(w, "")
    if not rest:
        return True
    return topic_overlap(raw, goal) > 0


def _squash(text: str) -> str:
    """어휘 매칭용 — 공백과 문장부호를 없앤 한 덩어리.

    설계서가 지적한 그 결함을 여기서 없앤다: 원문 부분문자열 매칭이면
    `"필요 없어"`(띄어쓰기)는 잡고 `"필요없어"`는 샌다. 양쪽 다 뭉개면 둘 다 잡힌다.
    """
    return _SPACE.sub("", _PUNCT.sub("", (text or "").lower()))


# ── 턴 문맥 ──────────────────────────────────────────────────────────────────
@dataclass
class TurnContext:
    """한 턴에서 관측된 것 전부. **호출자가 채워 준다** — 여기서 조회하지 않는다."""

    user_message: str = ""
    ai_response: str = ""
    tools_called: Set[str] = field(default_factory=set)   # 이번 턴에 실행된 도구 이름
    tool_errors: int = 0                                  # 연속 도구 오류 수
    agent_failed: bool = False
    # belief/desire 변화 — 사후 데몬이 이미 prev/new 를 손에 쥐고 있어 추가 비용 0.
    belief_goals: Set[str] = field(default_factory=set)
    prev_belief_goals: Set[str] = field(default_factory=set)
    desire_items: Set[str] = field(default_factory=set)
    prev_desire_items: Set[str] = field(default_factory=set)

    def called_any(self, *names: str) -> bool:
        return bool(self.tools_called & set(names))


@dataclass
class Decision:
    """재숙고 결과.

    설계서 부록 B 는 `should_reconsider` 가 문자열 하나를 돌려주는 것으로 적혀 있으나,
    호출자는 **갱신된 `miss_streak` 과 판정 이유**가 함께 필요하다 — 전자는 저장해야
    하고 후자는 `intention_events` 에 남아야 한다(ORC-105). 문자열만 돌려주면 호출자가
    overlap 을 다시 계산하게 되어 규칙이 두 곳에 생긴다.
    """

    action: str                 # KEEP | SUSPEND | DROP | NEEDS_REPLAN | COMPLETE
    reason: str = ""
    miss_streak: int = 0
    overlap: float = 0.0

    def __bool__(self) -> bool:
        """`if decision:` 이 '상태를 바꿔야 한다' 로 읽히게."""
        return self.action != "KEEP"


# ── 재숙고 (§9.2 단락 평가) ──────────────────────────────────────────────────
def should_reconsider(intention, turn: TurnContext,
                      hi: float = HI, lo: float = LO,
                      miss_limit: int = MISS_LIMIT) -> Decision:
    """우선순위 순으로 **첫 히트에서 정지**한다. 전부 O(1), LLM 0.

    `intention` 은 `.goal` 과 `.miss_streak` 만 읽는다(덕 타이핑) — 테스트가 DB 없이
    돌 수 있어야 하기 때문이다(Phase 3 종료조건 6).
    """
    msg = _squash(turn.user_message)
    goal = getattr(intention, "goal", "") or ""
    overlap = topic_overlap(turn.user_message, goal)
    miss = int(getattr(intention, "miss_streak", 0) or 0)

    # 1. 명시적 중단 — 짧은 메시지 한정. 긴 문장 속의 "그만" 은 대개 다른 뜻이다.
    #    그리고 **이 작업을** 가리킬 때만(_abort_targets).
    if len(msg) <= 20 and any(w in msg for w in ABORT_WORDS) \
            and not any(n in msg for n in ABORT_NEGATORS) \
            and _abort_targets(msg, turn.user_message, goal):
        return Decision("DROP", "사용자가 중단을 지시", miss, overlap)

    # 2. 명시적 전환
    if any(w in msg for w in SWITCH_WORDS):
        return Decision("NEEDS_REPLAN", "전환 발화", miss, overlap)

    # 3. 실행이 무너졌다
    if turn.agent_failed:
        return Decision("NEEDS_REPLAN", "agent 실패", miss, overlap)
    if turn.tool_errors >= 2:
        return Decision("NEEDS_REPLAN", "도구 오류 2연속", miss, overlap)

    # 4. belief 의 goal 집합이 바뀌었다.
    #    ⚠ 추출기는 매 턴 목록 **전체를 재생성**한다. 단순 집합 비교는 거의 항상
    #    "변했다" 가 되므로 유사도 바닥을 둔다. 그리고 이전 값이 비어 있으면
    #    (첫 턴) 변화로 보지 않는다 — 처음은 언제나 '다르다'.
    if turn.prev_belief_goals and turn.belief_goals:
        if _jaccard(turn.prev_belief_goals, turn.belief_goals) < BELIEF_GOAL_FLOOR:
            return Decision("NEEDS_REPLAN", "belief 목표 변화", miss, overlap)

    # 5. desire 가 바뀌었다
    if turn.prev_desire_items and turn.desire_items \
            and turn.prev_desire_items != turn.desire_items:
        return Decision("NEEDS_REPLAN", "desire 변화", miss, overlap)

    # 6. 관련 없는 턴이 이어졌다 (ORC-311 — **두 신호가 합의할 때만** 센다)
    advanced = turn.called_any("advance_intention", "finish_intention", "update_intention")
    if advanced or overlap >= hi:
        return Decision("KEEP", "진행 중", 0, overlap)      # 카운터 리셋
    if overlap < lo:
        miss += 1
        # ⚠ 들여쓰기가 규칙이다. 이 판정을 `if overlap < lo` **밖**에 두면
        #   miss 가 이미 한도인 의도가 `lo ≤ overlap < hi` 인 턴에서도 즉시
        #   재-suspend 된다. 신호 6은 두 조건이 **함께** 성립해야 한다.
        if miss >= miss_limit:
            return Decision("SUSPEND", "%d턴 연속 무관(topic_drift)" % miss, miss, overlap)
        return Decision("KEEP", "무관 %d턴" % miss, miss, overlap)

    # lo ≤ overlap < hi — 애매하다. 세지도 리셋하지도 않는다.
    return Decision("KEEP", "판단 보류", miss, overlap)


def has_resume_pattern(message: str) -> bool:
    """ORC-312 경로 2 — "아까", "이어서", "다시" 같은 재개 발화인가.

    **이것은 '어느 작업을' 은 말해 주지 않는다.** 대상 선택은 `pick_resume_target` 이다.
    """
    return any(w in _squash(message) for w in RESUME_WORDS)


def should_resume(intention, message: str, hi: float = HI) -> bool:
    """이 의도 하나만 놓고 볼 때 재개 신호가 있는가 (ORC-312 경로 1·2).

    suspend 는 두 신호 합의가 지키지만 **재개는 단독 판정**이라, 임계가 높으면
    사용자가 *"아까 그거 계속"* 이라고 해도 아무 일이 안 일어나고 아무도 모른다.
    그래서 유사도 말고 발화 패턴이라는 두 번째 문을 둔다.

    ⚠ 후보가 여럿일 때 이 함수만 쓰면 안 된다 — 경로 2 는 대상을 지목하지 못해서
    **아무 의도에나 참**이 된다. 반드시 `pick_resume_target` 을 쓸 것.
    """
    if getattr(intention, "status", "") != "suspended":
        return False
    if topic_overlap(message, getattr(intention, "goal", "") or "") >= hi:
        return True
    return has_resume_pattern(message)


def pick_resume_target(intentions: Iterable[Any], message: str, hi: float = HI):
    """멈춘 의도 여럿 중 **이 발화가 가리키는 하나**를 고른다. 없으면 None.

    **모호하면 아무것도 고르지 않는다.** 이것이 이 함수의 존재 이유다.
    경로 2("아까 그거 계속")는 대상을 말해 주지 않으므로, 후보가 여럿일 때
    발화 패턴만으로 하나를 되살리면 **엉뚱한 작업이 조용히 프롬프트에 실린다.**
    아무것도 안 되살리는 것보다 나쁘다 — 사용자는 자기가 말한 그 작업이 재개된 줄
    안다. 모호한 경우의 정답은 이미 있다: 모델이 `resume_intention()` 을 id 없이
    부르면 멈춘 작업 목록이 반환값으로 돌아온다(ORC-312-a).

    판정 순서:
      1. overlap 이 HI 이상인 것이 있으면 그중 최고 — 발화가 대상을 특정했다
      2. 재개 패턴이 있고 후보가 하나뿐이면 그것 — 모호하지 않다
      3. 재개 패턴이 있고 overlap 최고값이 **유일**하면 그것 — 근거가 있다
      4. 그 외 → None
    """
    cands = [x for x in intentions if getattr(x, "status", "") == "suspended"]
    if not cands:
        return None
    scored = sorted(((topic_overlap(message, getattr(x, "goal", "") or ""), x)
                     for x in cands), key=lambda t: -t[0])
    top = scored[0][0]
    if top >= hi:
        return scored[0][1]
    if not has_resume_pattern(message):
        return None
    if len(scored) == 1:
        return scored[0][1]
    if top > 0 and top > scored[1][0]:
        return scored[0][1]
    return None                      # 모호하다 — 도구에 맡긴다


# ── done_signals (ORC-306) ───────────────────────────────────────────────────
_SUPPORTED_SIGNALS = ("tool_called", "tools_all", "min_findings", "min_advances")


def evaluate_done_signals(intention, turn: TurnContext, memory: List[Dict[str, Any]],
                          *, tool_calls_lifetime: Optional[Set[str]] = None,
                          advance_count: int = 0) -> bool:
    """기계 검증 가능한 완료 술어. 참이면 LLM 없이 즉시 완료로 닫아도 된다.

    **수명 누적치는 호출자가 넣어 준다**(ORC-306-a-1). `turn.tools_called` 는 단일 턴
    수집분이라 "이 의도 **수명 중** 호출됐는가" 를 답할 수 없고, `min_advances` 는
    `intention_events` 조회가 필요한데 이 모듈은 DB 를 모른다.

    지원하지 않는 키는 **무시**한다(ORC-306-c) — 예외를 던지지 않는다(ORC-R5).
    지원 술어가 하나도 없으면 `False`(= 판정 불가, 다른 경로에 맡긴다).
    """
    sig = getattr(intention, "done_signals", None)
    if not isinstance(sig, dict) or not sig:
        return False
    lifetime = set(tool_calls_lifetime or ()) | set(turn.tools_called or ())

    checked = 0
    for key, want in sig.items():
        if key not in _SUPPORTED_SIGNALS:
            continue                                   # ORC-306-c
        try:
            if key == "tool_called":
                if not want or str(want) not in lifetime:
                    return False
            elif key == "tools_all":
                need = {str(x) for x in (want or []) if x}
                if not need or not need <= lifetime:
                    return False
            elif key == "min_findings":
                n = sum(1 for m in (memory or []) if (m or {}).get("kind") == "finding")
                if n < int(want):
                    return False
            elif key == "min_advances":
                if int(advance_count) < int(want):
                    return False
        except (TypeError, ValueError):
            continue                                   # 값이 이상하면 그 술어만 무시
        checked += 1

    return checked > 0
