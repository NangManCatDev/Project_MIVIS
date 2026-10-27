# -*- coding: utf-8 -*-
"""latency_baseline / payload_baseline 채취 (설계서 ORC-R1-c, ORC-R2-b).

**사용법**

    1) 앱을 평소처럼 쓴다. 일반 대화 30턴 이상 (여러 번 껐다 켜도 된다 — 로그에 쌓인다).
    2) python tools/collect_baseline.py
    3) 결과가 baseline.json 으로 저장된다. 이후 Phase 의 회귀 판정에 이 파일을 쓴다.

**무엇을 재는가**

    · latency_baseline — 단계별 소요의 p50/p95. 특히 first_token(첫 토큰까지)이
      ORC-R2 의 판정 대상이다. "BDI 를 붙였더니 느려졌다" 를 **느낌이 아니라 수치로**
      판정하려면 붙이기 전 값이 있어야 한다.
    · payload_baseline — 활성 의도가 **없는** 턴의 프롬프트 BDI 해시 / tools= 해시 /
      API 콜 수. ORC-R1 이 "활성 의도 없는 턴은 기준선과 같다" 를 요구하는데,
      그 '기준선' 이 바로 이 값이다.

**주의 둘**

1. 표본 30턴 미만이면 p95 를 내지 않는다(ORC-R2-b). 적은 표본의 p95 는 숫자가
   나오긴 하지만 아무것도 뜻하지 않는다 — 그걸 기준선이라 부르면 이후 모든 판정이
   그 위에 선다.
2. 이 줄에는 **동기 경로만** 담긴다. `belief_extract`·`belief_persist`·`reconsider` 는
   사후 데몬이 `_trace_end` **뒤에** 채우므로 여기 안 보인다. 그게 맞다 —
   ORC-R2 가 지키려는 것은 *사용자가 기다리는 시간*이고, 데몬은 지연 예산이 없다.
   데몬 단계는 BDI 탭의 흐름도에서 본다.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
from collections import defaultdict

MIN_SAMPLES = 30            # ORC-R2-b
LOG_CANDIDATES = ["mivis.log", "../mivis.log"]

TIMING = re.compile(r"\[turn_timing\] cid=(?P<cid>\S+) total=(?P<total>[\d.]+)ms (?P<parts>.*)")
# 신형: orch=… orch_len=… tools=… n_tools=… bdi=… bdi_len=… calls=… active=…
PROBE = re.compile(
    r"\[payload_probe\] orch=(?P<orch>\w+) orch_len=(?P<orch_len>\d+)"
    r" tools=(?P<tools>\w+) n_tools=(?P<n>\d+)"
    r" bdi=(?P<bdi>\w+) bdi_len=(?P<len>\d+) calls=(?P<calls>\S+) active=(?P<active>\S+)")
# 구형(orch 축 도입 전). 판정 축이 없으므로 참고만 한다.
PROBE_OLD = re.compile(
    r"\[payload_probe\] bdi=(?P<bdi>\w+) tools=(?P<tools>\w+) n_tools=(?P<n>\d+)"
    r" bdi_len=(?P<len>\d+) calls=(?P<calls>\S+)(?: active=(?P<active>\S+))?")


def find_log(explicit=None):
    for p in ([explicit] if explicit else []) + LOG_CANDIDATES:
        if p and os.path.isfile(p):
            return p
    return None


def percentile(vals, pct):
    """가장 가까운 순위(nearest-rank). app_parts/trace.py 의 _percentile 과 같은 정의를 쓴다 —
    정의가 다르면 여기서 잰 기준선과 앱이 내는 값이 어긋난다."""
    import math
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    k = max(1, math.ceil(pct / 100.0 * len(v)))
    return round(v[min(k, len(v)) - 1], 3)


def main(argv):
    log = find_log(argv[1] if len(argv) > 1 else None)
    if not log:
        print("mivis.log 를 못 찾았습니다. 앱을 한 번 실행한 뒤 다시 돌리거나,")
        print("  python tools/collect_baseline.py <로그경로>")
        return 2
    print("로그: %s" % os.path.abspath(log))

    stages = defaultdict(list)
    totals = []
    probes = []
    for line in io.open(log, encoding="utf-8", errors="replace"):
        m = TIMING.search(line)
        if m:
            totals.append(float(m.group("total")))
            for part in m.group("parts").split(";"):
                if "=" in part:
                    name, val = part.split("=", 1)
                    try:
                        stages[name].append(float(val))
                    except ValueError:
                        pass
            continue
        m = PROBE.search(line) or PROBE_OLD.search(line)
        if m:
            probes.append(m.groupdict())

    n_turns = len(totals)
    print("턴 표본: %d" % n_turns)

    # 표본 게이트는 **p95 에만** 적용된다. payload 판정(해시 일치)은 백분위가 아니라
    # 표본 수와 무관하므로, 게이트가 그것까지 막으면 안 된다 — 실제로 그렇게
    # 막혀서 8턴 로그의 판정이 통째로 사라졌다.
    enough = n_turns >= MIN_SAMPLES
    latency = {}
    if not enough:
        print("*** %d턴뿐이라 p95 는 내지 않습니다(ORC-R2-b: 최소 %d턴)."
              % (n_turns, MIN_SAMPLES))
        print("    일반 대화를 %d턴 더 하면 지연 기준선이 나옵니다." % (MIN_SAMPLES - n_turns))
    else:
        latency = {name: {"n": len(v), "p50": percentile(v, 50), "p95": percentile(v, 95)}
                   for name, v in sorted(stages.items())}
        latency["_total"] = {"n": n_turns, "p50": percentile(totals, 50),
                             "p95": percentile(totals, 95)}
        print("\n=== latency_baseline (ms) ===")
        for name, s in latency.items():
            print("  %-18s n=%-4d p50=%-8s p95=%s" % (name, s["n"], s["p50"], s["p95"]))

    # payload_baseline — **활성 의도가 없는 턴**만 골라야 한다. 활성 턴을 섞으면
    # 기준선이 '평균' 이 되어 ORC-R1 이 영원히 통과도 실패도 하지 않는다.
    idle = [p for p in probes if (p.get("active") or "False") == "False"]
    payload = {}
    if not idle:
        print("\n[payload_probe] 줄이 없습니다 — 이 로그는 Phase 0 이전 것일 수 있습니다.")
    elif "orch" not in (idle[-1] or {}) or idle[-1].get("orch") is None:
        print("\n=== payload_baseline ===")
        print("  이 로그는 **구형 형식**입니다(판정 축 orch 가 없음). 참고값만 냅니다:")
        print("    도구 수 %s / tools 해시 %d종" % (idle[-1]["n"], len({p["tools"] for p in idle})))
        print("  앱을 한 번 더 쓰면 신형 줄이 쌓이고 그때 판정할 수 있습니다.")
    else:
        last = idle[-1]
        orch_hashes = {p["orch"] for p in idle}
        tool_hashes = {p["tools"] for p in idle}
        orch_lens = {int(p["orch_len"]) for p in idle}
        # **판정은 orch 축으로만.** belief/desire 는 이 작업 이전부터 매 턴 재추출되는
        # 값이라 정당하게 바뀐다 — 같이 해시하면 ORC-R1 이 영원히 통과할 수 없다.
        ok_orch = len(orch_hashes) == 1 and orch_lens == {0}
        ok_tools = len(tool_hashes) == 1
        payload = {
            "prompt_orch_sha256_prefix": last["orch"],
            "prompt_orch_len": int(last["orch_len"]),
            "tools_sha256_prefix": last["tools"],
            "tool_count": int(last["n"]),
            "idle_samples": len(idle),
            "orch_stable": ok_orch,
            "tools_hash_stable": ok_tools,
            "prompt_bdi_len_range": [min(int(p["len"]) for p in idle),
                                     max(int(p["len"]) for p in idle)],
        }
        print("\n=== payload_baseline (비활성 턴 %d개) ===" % len(idle))
        print("  의도 블록(판정 축) : %s  len=%s  (%s)" % (
            last["orch"], sorted(orch_lens),
            "통과 — 비활성 턴에 의도 기여분 0" if ok_orch else "*** 위반"))
        print("  tools= 해시        : %s  (%s)" % (
            last["tools"], "안정" if ok_tools else "*** %d종 — 불안정" % len(tool_hashes)))
        print("  도구 수            : %s" % last["n"])
        print("  belief+desire 길이 : %d~%d  (참고값 — 매 턴 변하는 게 정상)"
              % (payload["prompt_bdi_len_range"][0], payload["prompt_bdi_len_range"][1]))
        if not ok_orch:
            print("\n  *** 비활성 턴인데 의도 블록이 실려 나갔습니다. ORC-R1 위반입니다.")
            print("      해시 %s / 길이 %s" % (sorted(orch_hashes), sorted(orch_lens)))
        if not ok_tools:
            print("\n  *** 비활성 턴인데 도구 목록이 흔들립니다. 해시: %s" % sorted(tool_hashes))

    out = {"latency_baseline": latency, "payload_baseline": payload,
           "source_log": os.path.abspath(log), "turns": n_turns}
    with io.open("baseline.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n저장: baseline.json")
    print("이 파일을 커밋하면 이후 Phase 가 '느려졌는가' 를 수치로 판정할 수 있습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
