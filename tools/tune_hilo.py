# -*- coding: utf-8 -*-
"""HI/LO 확정 — 튜닝셋에서만 고르고, 검증셋은 마지막에 **한 번만** 본다.

설계서 §22 Phase 3 종료조건 7. 판정 기준:
  · suspend 오탐 ≤ 1  — `related` 인데 overlap < LO 라 miss 로 세는 턴
  · 재개 실패 = 0     — `resume` 인데 should_resume 이 거짓인 턴
"""
import json
import sys

sys.path.insert(0, ".")
from main.bdi import policy

data = json.load(open("main/bdi/hilo_holdout.json", encoding="utf-8"))
turns = data["turns"]
tune = [t for t in turns if t["split"] == "tune"]
hold = [t for t in turns if t["split"] == "holdout"]
print("튜닝 %d턴 / 검증 %d턴" % (len(tune), len(hold)))
for name, s in (("튜닝", tune), ("검증", hold)):
    from collections import Counter
    print("  %s 라벨 분포: %s" % (name, dict(Counter(t["label"] for t in s))))


def score(rows, hi, lo):
    """(suspend 오탐, 재개 실패, related 인데 HI 미만인 수)"""
    fp = fail_resume = weak = 0
    for t in rows:
        ov = policy.topic_overlap(t["message"], t["goal"])
        if t["label"] == "related":
            if ov < lo:
                fp += 1              # 무관으로 세어 결국 잘못 물러난다
            if ov < hi:
                weak += 1            # miss 는 안 세지만 '진행' 으로도 못 본다
        elif t["label"] == "unrelated":
            if ov >= lo:
                pass                 # 덜 세는 것은 안전한 방향(느리게 물러날 뿐)
        elif t["label"] == "resume":
            class _I:
                status = "suspended"
                goal = t["goal"]
            if not policy.should_resume(_I(), t["message"], hi=hi):
                fail_resume += 1
    return fp, fail_resume, weak


print("\n=== 튜닝셋 스윕 ===")
cands = []
for hi in [0.20, 0.25, 0.30, 0.35, 0.40]:
    for lo in [0.05, 0.08, 0.10, 0.12, 0.15]:
        if lo >= hi:
            continue
        fp, fr, weak = score(tune, hi, lo)
        cands.append((fp, fr, weak, hi, lo))
        print("  HI=%.2f LO=%.2f → 오탐 %d, 재개실패 %d, 약한관련 %d" % (hi, lo, fp, fr, weak))

# 고르는 기준: 오탐 → 재개실패 → 약한관련. 여기까지가 1차 기준이다.
best_cost = min((c[0], c[1], c[2]) for c in cands)
plateau = [c for c in cands if (c[0], c[1], c[2]) == best_cost]
print("\n무오탐 평탄구간 %d개: HI ∈ [%.2f, %.2f], LO ∈ [%.2f, %.2f]"
      % (len(plateau), min(c[3] for c in plateau), max(c[3] for c in plateau),
         min(c[4] for c in plateau), max(c[4] for c in plateau)))

# 평탄구간 안에서는 **여유(margin)** 로 고른다.
#   LO — 구간 가운데. 경계에 붙이면 실사용 문장 하나로 판정이 뒤집힌다.
#   HI — 구간 아래끝. 높이면 관련 발화가 '판단 보류' 로 떨어져 miss 가 주제만으로는
#        영영 리셋되지 않는다(= 약한관련 지표가 커진다).
los = sorted({c[4] for c in plateau})
HI = min(c[3] for c in plateau)
LO = los[len(los) // 2]
chosen = next(c for c in plateau if c[3] == HI and c[4] == LO)
print("튜닝셋 확정: HI=%.2f LO=%.2f (오탐 %d, 재개실패 %d, 약한관련 %d)"
      % (HI, LO, chosen[0], chosen[1], chosen[2]))

print("\n=== 검증셋 (여기서 처음 본다) ===")
fp, fr, weak = score(hold, HI, LO)
print("  suspend 오탐 : %d  (기준 ≤ 1)" % fp)
print("  재개 실패    : %d  (기준 = 0)" % fr)
print("  약한 관련    : %d  (참고값)" % weak)
passed = (fp <= 1 and fr == 0)
print("\n판정:", "통과" if passed else "*** 실패 ***")

if not passed or True:
    print("\n--- 검증셋 상세 ---")
    for t in hold:
        ov = policy.topic_overlap(t["message"], t["goal"])
        mark = ""
        if t["label"] == "related" and ov < LO:
            mark = "  ← 오탐"
        if t["label"] == "resume":
            class _I:
                status = "suspended"
                goal = t["goal"]
            if not policy.should_resume(_I(), t["message"], hi=HI):
                mark = "  ← 재개 실패"
        print("  %-9s ov=%.3f  %s%s" % (t["label"], ov, t["message"], mark))

sys.exit(0 if passed else 1)
