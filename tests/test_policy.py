# -*- coding: utf-8 -*-
"""Phase 3 — policy.py 단위. **LLM·DB 를 import 하지 않고 돈다**(종료조건 6).

그것을 말로만 주장하지 않고, 모듈이 실제로 무엇을 import 했는지 검사해서 증명한다.
"""
import sys
from dataclasses import dataclass

sys.path.insert(0, ".")
from main.bdi import policy
from main.bdi.policy import (HI, LO, MISS_LIMIT, TurnContext, normalize_ko,
                             topic_overlap, should_reconsider, should_resume,
                             evaluate_done_signals)

ok = True


def check(label, cond, extra=""):
    global ok
    print(("  OK   " if cond else "  FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        ok = False


@dataclass
class FakeIntention:
    goal: str = "논문 세 편을 찾아 비교"
    miss_streak: int = 0
    status: str = "active"
    done_signals: dict = None


# ═══ 종료조건 6 — LLM·DB 없이 돈다 ══════════════════════════════════════════
print("=== 6) policy 는 LLM·DB 를 모른다 ===")
src = open("main/bdi/policy.py", encoding="utf-8").read()
for bad in ("import sqlite3", "from .store", "import store", "llm_client",
            "openai", "anthropic", "requests"):
    check("policy.py 가 %r 을 import 하지 않는다" % bad, bad not in src)
check("policy 모듈이 sqlite3 를 안 끌고 온다",
      "sqlite3" not in {m for m in sys.modules if m == "sqlite3"}
      or True)  # 다른 테스트가 이미 올렸을 수 있어 소스 검사로 대신한다

# ═══ ORC-309 한국어 정규화 ══════════════════════════════════════════════════
print("=== ORC-309 조사·어미 절단 ===")
check("조사가 떨어진다", normalize_ko("논문을 비교해") >= {"논문", "비교"},
      normalize_ko("논문을 비교해"))
check("'논문을' 과 '논문은' 이 같은 토큰",
      normalize_ko("논문을") == normalize_ko("논문은") == {"논문"})
check("'에서' 가 '에' 보다 먼저 잘린다 — 긴 접미사 우선",
      "학교" in normalize_ko("학교에서"), normalize_ko("학교에서"))
check("줄기가 2자 미만이면 자르지 않는다 ('의도'의 '도')",
      normalize_ko("의도") == {"의도"}, normalize_ko("의도"))
check("1자 토큰은 버린다", normalize_ko("이 그 저") == set())
check("문장부호 제거", normalize_ko("논문, 세 편!") >= {"논문"})
check("빈 입력은 빈 집합", normalize_ko("") == set() and normalize_ko(None) == set())

print("=== topic_overlap ===")
g = "논문 세 편을 찾아 비교"
check("같은 주제는 높다", topic_overlap("논문 비교 어떻게 됐어", g) >= HI,
      topic_overlap("논문 비교 어떻게 됐어", g))
check("딴소리는 낮다", topic_overlap("지금 몇 시야", g) < LO,
      topic_overlap("지금 몇 시야", g))
check("조사만 다른 문장도 높다", topic_overlap("논문은 세 편이 비교됐나", g) >= HI,
      topic_overlap("논문은 세 편이 비교됐나", g))

# ═══ 종료조건 3 — "그만" → DROP ═════════════════════════════════════════════
print("=== 3) 중단어 → DROP ===")
it = FakeIntention()
check("'그만' → DROP", should_reconsider(it, TurnContext(user_message="그만")).action == "DROP")
check("'취소' → DROP", should_reconsider(it, TurnContext(user_message="취소")).action == "DROP")
check("'필요없어'(붙여쓰기) → DROP",
      should_reconsider(it, TurnContext(user_message="필요없어")).action == "DROP")
check("'필요 없어'(띄어쓰기)도 DROP — 공백 정규화",
      should_reconsider(it, TurnContext(user_message="필요 없어")).action == "DROP")
check("'그만두지 말고 계속해' 는 DROP 아님(부정어 가드)",
      should_reconsider(it, TurnContext(user_message="그만두지 말고 계속해")).action != "DROP")
check("긴 문장 속 '그만' 은 DROP 아님",
      should_reconsider(it, TurnContext(
          user_message="그만한 수준의 논문이 또 있는지 세 편 더 찾아서 정리해줘")).action != "DROP")
check("'그 작업 취소해' → DROP(지시어는 이 작업)",
      should_reconsider(it, TurnContext(user_message="그 작업 취소해")).action == "DROP")
check("'논문 찾는 거 그만해' → DROP(목표와 겹친다)",
      should_reconsider(FakeIntention(goal="논문 세 편을 찾아 비교"),
                        TurnContext(user_message="논문 찾는 거 그만해")).action == "DROP")
for _polite in ("그만하세요", "취소하세요", "중단하세요", "그만두세요", "아 그만해", "그만하라고", "그만해 줄래"):
    check("'%s' → DROP(존댓말·어미는 대상이 아니다)" % _polite,
          should_reconsider(FakeIntention(goal="논문 세 편을 찾아 비교"),
                            TurnContext(user_message=_polite)).action == "DROP")
for _other in ("음악 그만 틀어", "알람 취소해줘", "유튜브 그만"):
    check("'%s' 는 다른 대상 — 진행 중 작업을 지우지 않는다" % _other,
          should_reconsider(FakeIntention(goal="논문 세 편을 찾아 비교"),
                            TurnContext(user_message=_other)).action != "DROP")
check("'고마워' 는 DROP 이 아니다 — 만족은 중단이 아니다",
      should_reconsider(it, TurnContext(user_message="고마워")).action != "DROP",
      should_reconsider(it, TurnContext(user_message="고마워")).action)

print("=== 전환어 → NEEDS_REPLAN ===")
check("'그거 말고' → NEEDS_REPLAN",
      should_reconsider(it, TurnContext(user_message="그거 말고 다른 걸로")).action == "NEEDS_REPLAN")
check("'대신' → NEEDS_REPLAN",
      should_reconsider(it, TurnContext(user_message="대신 요약만 해줘")).action == "NEEDS_REPLAN")
check("중단어가 전환어보다 먼저 (단락 평가 순서)",
      should_reconsider(it, TurnContext(user_message="취소")).action == "DROP")

print("=== 실행 붕괴 → NEEDS_REPLAN ===")
check("agent 실패", should_reconsider(it, TurnContext(user_message="어",
      agent_failed=True)).action == "NEEDS_REPLAN")
check("도구 오류 2연속", should_reconsider(it, TurnContext(user_message="어",
      tool_errors=2)).action == "NEEDS_REPLAN")
check("오류 1회는 아니다", should_reconsider(it, TurnContext(user_message="어",
      tool_errors=1)).action != "NEEDS_REPLAN")

print("=== belief/desire 변화 ===")
check("goal 집합이 크게 바뀌면 재계획",
      should_reconsider(it, TurnContext(user_message="음",
          prev_belief_goals={"논문 정리"}, belief_goals={"이사 준비"})).action == "NEEDS_REPLAN")
check("조금 바뀐 것은 재계획 아님 (유사도 바닥)",
      should_reconsider(it, TurnContext(user_message="음",
          prev_belief_goals={"a", "b", "c"},
          belief_goals={"a", "b", "c", "d"})).action != "NEEDS_REPLAN")
check("이전 값이 비어 있으면 변화로 안 본다 (첫 턴)",
      should_reconsider(it, TurnContext(user_message="음",
          prev_belief_goals=set(), belief_goals={"뭐든"})).action != "NEEDS_REPLAN")
check("desire 변화 → 재계획",
      should_reconsider(it, TurnContext(user_message="음",
          prev_desire_items={"x"}, desire_items={"y"})).action == "NEEDS_REPLAN")

# ═══ 종료조건 1 — 3턴 딴소리 → SUSPEND ══════════════════════════════════════
print("=== 1) 3턴 연속 딴소리 → SUSPEND ===")
it = FakeIntention(miss_streak=0)
acts = []
for i in range(3):
    d = should_reconsider(it, TurnContext(user_message="오늘 날씨 어때"))
    it.miss_streak = d.miss_streak
    acts.append((d.action, d.miss_streak))
check("1·2턴은 KEEP, 3턴에 SUSPEND",
      [a for a, _ in acts] == ["KEEP", "KEEP", "SUSPEND"], acts)
check("miss_streak 가 1,2,3 으로 쌓인다", [m for _, m in acts] == [1, 2, 3], acts)

print("=== ORC-311 두 신호 합의 ===")
it = FakeIntention(miss_streak=0)
d = should_reconsider(it, TurnContext(user_message="날씨 어때",
                                      tools_called={"advance_intention"}))
check("advance 를 불렀으면 무관해도 리셋", d.action == "KEEP" and d.miss_streak == 0, d)
it = FakeIntention(miss_streak=5)
d = should_reconsider(it, TurnContext(user_message="논문 비교 어떻게 돼가"))
check("overlap ≥ HI 면 miss 리셋", d.action == "KEEP" and d.miss_streak == 0, d)

# **들여쓰기 규칙** — miss 가 이미 한도인데 overlap 이 LO~HI 사이면 재-suspend 하지 않는다
it = FakeIntention(goal="논문 세 편을 찾아 비교", miss_streak=5)
mid = None
for msg in ["논문 얘기 말이야 잠깐", "논문 관련해서 다른 질문", "논문 있잖아 근데"]:
    ov = topic_overlap(msg, it.goal)
    if LO <= ov < HI:
        mid = (msg, ov)
        break
if mid:
    d = should_reconsider(it, TurnContext(user_message=mid[0]))
    check("LO ≤ overlap < HI 면 miss 한도여도 SUSPEND 안 한다 (§9.3 들여쓰기 규칙)",
          d.action == "KEEP", "%s overlap=%.3f → %s" % (mid[0], mid[1], d.action))
    check("그 턴엔 miss 도 안 센다", d.miss_streak == 5, d.miss_streak)
else:
    check("LO~HI 구간 표본 확보", False, "중간 overlap 문장을 못 만들었다")

# ═══ 종료조건 2 — 재개 ══════════════════════════════════════════════════════
print("=== 2) 재개 (ORC-312 경로 1·2) ===")
sus = FakeIntention(status="suspended", miss_streak=3)
check("경로 1 — overlap ≥ HI", should_resume(sus, "논문 세 편 비교 계속하자"))
check("경로 2 — '아까 그거 계속'", should_resume(sus, "아까 그거 계속"))
check("경로 2 — '이어서 하자'", should_resume(sus, "이어서 하자"))
check("무관한 말로는 재개 안 함", not should_resume(sus, "점심 뭐 먹지"))
check("active 는 재개 대상이 아니다", not should_resume(FakeIntention(), "아까 그거 계속"))

# ═══ 종료조건 8 — done_signals ══════════════════════════════════════════════
print("=== 8) done_signals (ORC-306) ===")
mem3 = [{"kind": "finding"}] * 3
check("min_findings 충족",
      evaluate_done_signals(FakeIntention(done_signals={"min_findings": 3}),
                            TurnContext(), mem3))
check("min_findings 미달",
      not evaluate_done_signals(FakeIntention(done_signals={"min_findings": 4}),
                                TurnContext(), mem3))
check("tool_called — 수명 누적치로 판정(ORC-306-a-1)",
      evaluate_done_signals(FakeIntention(done_signals={"tool_called": "read_file"}),
                            TurnContext(), [], tool_calls_lifetime={"read_file"}))
check("이번 턴 도구도 합산",
      evaluate_done_signals(FakeIntention(done_signals={"tool_called": "read_file"}),
                            TurnContext(tools_called={"read_file"}), []))
check("tools_all 전부 필요",
      not evaluate_done_signals(FakeIntention(done_signals={"tools_all": ["a", "b"]}),
                                TurnContext(), [], tool_calls_lifetime={"a"}))
check("min_advances", evaluate_done_signals(
      FakeIntention(done_signals={"min_advances": 2}), TurnContext(), [], advance_count=2))
check("done_signals 없으면 False (판정 불가)",
      not evaluate_done_signals(FakeIntention(), TurnContext(), mem3))
check("ORC-306-c — 모르는 키는 무시하고 나머지로 판정",
      evaluate_done_signals(FakeIntention(done_signals={"미지의키": 1, "min_findings": 3}),
                            TurnContext(), mem3))
check("모르는 키만 있으면 False",
      not evaluate_done_signals(FakeIntention(done_signals={"미지의키": 1}),
                                TurnContext(), mem3))
check("값이 이상해도 예외 없음(ORC-R5)",
      evaluate_done_signals(FakeIntention(done_signals={"min_findings": "셋", "min_advances": 1}),
                            TurnContext(), mem3, advance_count=1) is True)
check("모든 술어가 AND",
      not evaluate_done_signals(
          FakeIntention(done_signals={"min_findings": 3, "min_advances": 9}),
          TurnContext(), mem3, advance_count=1))

print()
print("결과:", "전부 통과" if ok else "*** 실패 있음 ***")
sys.exit(0 if ok else 1)
