# -*- coding: utf-8 -*-
"""턴 예산 + BDI 레일 — 폰 통화 화면의 두 계측 카드가 읽는 값.

이 모듈이 있는 이유
-------------------
설계서 §6.4 는 "단계 이름만 반복 점등하면 정보량이 0이므로 **실제 분기**를 표현한다"고
못 박았고, §8.1 은 한 턴을 다섯 구간(tx/stt/llm/tts/play)으로 갈라 800ms 데드라인을
건다. 그 둘은 **실측이 있어야만** 의미가 있다. 프로토타입(mivis_mobile_v9.html)은
`Math.random()` 으로 예산을 만드는데 그건 데모라서 그런 것이다. 실물에서 랜덤 지연을
보여 주면 계측기가 아니라 장식이고, 장식은 사람이 그 수치를 믿게 만든 다음 배신한다.

그래서 여기서는 **못 잰 구간을 0 으로 채우지 않는다.** null 로 남긴다 —
0ms 는 화면에서 "빨랐다"로 읽히지 "안 쟀다"로 읽히지 않는다. 폰은 null 을 보고
그 구간(또는 카드 전체)을 숨긴다. 설계서 §1.2 '상태 정직성'이 이 규칙의 근거다.

무엇을 나누고 무엇을 합쳤는가
-----------------------------
    TurnBudget   시간만 잰다. 시계를 주입받아 테스트가 결정적이다.
    BdiRail      단계 전이만 센다. 시간은 자기 t0 하나뿐이다.
    MetricsStore 위 둘을 cid 로 묶고, 링버퍼·이벤트 큐·파일 로그를 맡는다.

둘을 한 클래스로 합치지 않은 이유: 수명이 다르다. 예산은 **턴**마다 새로 나고
링버퍼에 쌓여 남지만, 레일은 **지금 한 턴**의 그림이라 다음 턴에 통째로 지워진다.

실시간 전달은 라우트가 아니라 통화 SSE 다
-----------------------------------------
`GET /v1/metrics/turn/{cid}` 는 '지나간 것 훑기'용이고, 진행 중인 턴은
`to_events()` 로 꺼내 CallSession.emit 에 실어 보낸다. 폰이 계측 카드 하나 때문에
두 번째 스트림을 여는 건 배터리 낭비다.

⚠ 이 모듈은 스스로 훅을 걸지 않는다. 기존 파일을 건드리지 않고 **기록 API 만**
   내놓는다. 어디에 걸 수 있고 어디는 아직 걸 자리가 없는지는 TRACE_TO_RAIL 과
   TRACE_PENDING 주석에 적어 두었다.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ⚠ 모듈 최상단에서 가져와야 한다. 이 파일은 `from __future__ import annotations` 라
# 애노테이션이 전부 문자열이고, FastAPI 는 그 문자열을 **모듈 전역**에서 해석한다.
# register() 안에서 import 하면 함수 지역 이름이라 전역에서 안 풀리고, 경로 인자를
# 쿼리 파라미터로 오인해 모든 엔드포인트가 422 로 죽는다(이 레포에서 실제로 겪었다).
try:
    from fastapi import Request
    _FASTAPI_OK = True
except Exception:                       # 게이트웨이가 없는 환경(테스트·헤드리스)
    Request = None                      # type: ignore
    _FASTAPI_OK = False

logger = logging.getLogger(__name__)

# ─── 턴 예산 (설계서 §8.1) ────────────────────────────────────────────────────
# 구간 순서 = 실제 시간 순서. 폰의 세그먼트 바가 이 순서로 그려진다.
STAGES: Tuple[str, ...] = ("tx", "stt", "llm", "tts", "play")
DEADLINE_MS = 800.0                     # 합계 데드라인. 넘으면 총합을 적색 처리한다.
# tx 는 **폰 시계와 PC 시계의 뺄셈**이라 기기 시계가 어긋나면 음수나 거대한 값이 나온다.
# 그런 값은 지연이 아니라 시계 오차이므로 지연으로 보고하면 안 된다.
MAX_TX_MS = 10_000.0
# 한 대화가 들고 있는 예산 기록 수. 라우트 기본 20개보다 넉넉히 둔다.
RING_TURNS = 40
DEFAULT_LIMIT = 20
# 통화가 아무리 많아도 이만큼만 들고 있는다(오래된 것부터 버린다).
MAX_CIDS = 64
# SSE 로 아직 안 나간 이벤트 상한. CallSession.emit 과 같은 태도 — 넘치면 버리고 센다.
MAX_PENDING_EVENTS = 256
# 사후 분석용 파일 로그 상한(바이트). 넘으면 .1 로 한 번 밀고 새로 쓴다.
LOG_MAX_BYTES = 2 * 1024 * 1024


class TurnBudget:
    """한 턴의 구간별 실소요를 재는 스톱워치.

    `start(turn_id)` → `mark(stage)` × N → `finish()`.

    시계를 주입받는다(clock/wall). 테스트가 sleep 없이 결정적으로 돌아야 하고,
    지속 시간과 tx 가 **다른 시계**를 써야 하기 때문이다:
        clock = monotonic — 구간 길이. NTP 보정이 뛰어도 뒤로 안 간다.
        wall  = 벽시계    — tx 는 폰이 찍은 epoch 와 비교하므로 monotonic 이 무의미하다.
    """

    def __init__(self, clock: Optional[Callable[[], float]] = None,
                 wall: Optional[Callable[[], float]] = None,
                 deadline_ms: float = DEADLINE_MS):
        self._clock = clock or time.monotonic
        self._wall = wall or time.time
        self._deadline = float(deadline_ms)
        self.turn_id: str = ""
        self._v: Dict[str, Optional[float]] = {s: None for s in STAGES}
        self._t0: Optional[float] = None
        self._last: Optional[float] = None
        self._notes: List[str] = []
        self._done = False

    # ── 수명 ──────────────────────────────────────────────────────────────
    def start(self, turn_id: str, sent_at_ms: Optional[float] = None) -> "TurnBudget":
        """턴 시작(= 서버가 발화를 받은 순간). sent_at_ms 는 폰이 찍은 발신 epoch(ms).

        sent_at_ms 가 없으면 tx 는 그냥 null 이다. 지어내지 않는다 — 현재 `/v1/call/{id}/say`
        본문에는 발신 시각 필드가 없어서(설계서 §7 에도 없다) 보통 여기로 온다.
        """
        self.turn_id = str(turn_id or "")
        self._v = {s: None for s in STAGES}
        self._notes = []
        self._done = False
        self._t0 = self._last = self._clock()
        if sent_at_ms is not None:
            self._set_tx(sent_at_ms)
        return self

    def _set_tx(self, sent_at_ms: float):
        try:
            delta = self._wall() * 1000.0 - float(sent_at_ms)
        except Exception:
            self._notes.append("tx 없음: 발신 시각을 숫자로 못 읽었다")
            return
        # ⚠ 음수 = 폰 시계가 PC 보다 앞선다. 거대값 = 폰 시계가 뒤졌거나 초/ms 단위를
        #    잘못 보냈다. 둘 다 '전송이 빨랐다/느렸다'가 아니라 **시계 오차**다.
        if delta < 0:
            self._notes.append("tx 버림: 기기 시계가 PC 보다 %dms 앞선다" % int(-delta))
            return
        if delta > MAX_TX_MS:
            self._notes.append("tx 버림: 발신 시각과 %.1f초 차 — 기기 시계가 어긋났다"
                               % (delta / 1000.0))
            return
        self._v["tx"] = round(delta, 1)

    def mark(self, stage: str, ms: Optional[float] = None) -> bool:
        """구간 하나가 **끝났다**고 기록한다. 값은 직전 경계 이후 경과.

        ms 를 직접 주면 그 값을 쓴다 — stt·play 처럼 **폰이 잰** 구간이 있기 때문이다
        (STT 를 폰이 하면 서버 t0 는 이미 그 뒤라 서버에서 잴 방법이 없다).
        경계는 어느 쪽이든 지금으로 옮긴다.

        같은 구간을 두 번 재면 **무시한다**. 덮어쓰면 앞 구간이 통째로 그 값에 먹히고,
        그건 배선 실수(예: 델타마다 mark('llm'))를 조용히 숫자로 바꿔 놓는 짓이다.
        """
        if stage not in self._v:
            logger.debug("모르는 예산 구간 무시: %r", stage)
            return False
        if self._done or self._t0 is None:
            return False
        if self._v[stage] is not None:
            logger.debug("이미 잰 구간 재측정 무시: %s (turn=%s)", stage, self.turn_id)
            return False
        now = self._clock()
        value = (now - (self._last or now)) * 1000.0 if ms is None else float(ms)
        self._last = now
        self._v[stage] = round(max(value, 0.0), 1)
        return True

    @property
    def open(self) -> bool:
        return self._t0 is not None and not self._done

    def has(self, stage: str) -> bool:
        return self._v.get(stage) is not None

    def finish(self, note: str = "") -> Optional[Dict[str, Any]]:
        """턴 마감. 못 잰 구간은 **null 로 남는다**.

        total 은 잰 구간의 합이다. 못 잰 게 있으면 실제보다 작으므로 `missing` 을 함께
        싣는다 — 폰이 "이 합계는 일부다"를 알아야 800ms 를 통과했다고 착각하지 않는다.
        (그래서 partial 인 total 로도 over 는 계산한다. 과소평가는 있어도 과대평가는 없다.)
        """
        if self._t0 is None:
            return None                 # start 없이 finish — 배선 실수. 값을 지어내지 않는다.
        self._done = True
        if note:
            self._notes.append(note)
        vals = [v for v in (self._v[s] for s in STAGES) if v is not None]
        total = round(sum(vals), 1) if vals else None
        missing = [s for s in STAGES if self._v[s] is None]
        out: Dict[str, Any] = {"turn_id": self.turn_id}
        out.update({s: self._v[s] for s in STAGES})
        out["total"] = total
        out["over"] = bool(total is not None and total > self._deadline)
        out["missing"] = missing
        out["partial"] = bool(missing)
        out["note"] = " / ".join(self._notes)
        return out


# ─── BDI 레일 (설계서 §6.4) ───────────────────────────────────────────────────
# 폰이 아는 이름 세 개. 어떤 별칭으로 불러도 여기로 접힌다.
RAIL_STAGES: Tuple[str, ...] = ("BEL", "DES", "INT")
_RAIL_ALIAS = {
    "bel": "BEL", "b": "BEL", "belief": "BEL", "신념": "BEL",
    "des": "DES", "d": "DES", "desire": "DES", "목표": "DES",
    "int": "INT", "i": "INT", "intention": "INT", "의도": "INT",
}


def _norm_rail_stage(stage: str) -> Optional[str]:
    s = _RAIL_ALIAS.get(str(stage or "").strip().lower())
    if s is None:
        logger.debug("모르는 BDI 단계 무시: %r", stage)
    return s


class BdiRail:
    """한 턴의 BDI 경로. `BEL ▸ DES×3 ▸ INT` 처럼 **분기**를 담는다.

    loops = 그 단계를 몇 번 돌았는가. 1 이면 정상, 2 이상이면 재계획(warn).
    kind  = ok | warn | bad. bad 는 폴백 — 한 번 나빠지면 그 턴 안에서 되돌리지 않는다
            (되돌리면 화면에서 "괜찮아졌네"로 읽히는데, 폴백한 사실은 사라지지 않는다).
    """

    def __init__(self, clock: Optional[Callable[[], float]] = None,
                 on_change: Optional[Callable[["BdiRail"], None]] = None):
        self._clock = clock or time.monotonic
        self.on_change = on_change
        self._muted = False
        self.reset()

    # ── 수명 ──────────────────────────────────────────────────────────────
    def reset(self):
        """새 턴. 레일은 '지금 한 턴'의 그림이라 턴마다 통째로 지운다."""
        self._path: List[Dict[str, Any]] = []
        self._op: str = ""
        self._op_locked = False
        self._t0: Optional[float] = None
        self._frozen: Optional[float] = None

    def end(self):
        """턴 종료 — ms 를 여기서 얼어붙인다(그 뒤 snapshot 이 계속 커지지 않게)."""
        if self._t0 is not None and self._frozen is None:
            self._frozen = self._clock()
            self._changed()

    # ── 기록 API (배선이 부르는 것) ───────────────────────────────────────
    def enter(self, stage: str, op: str = "") -> bool:
        """그 단계에 들어갔다(처음이면 점등). 작업 설명만 갱신될 수도 있다.

        ⚠ **재진입은 loops 를 올리지 않는다.** 이 레포의 한 턴은 같은 층을 두 번 지난다 —
           턴 중에 belief 를 *주입*하고(belief_load), 답을 낸 뒤 데몬 스레드가 belief 를
           *추출*한다(belief_extract). 재진입을 곧 재계획으로 세면 **모든 정상 턴이**
           `BEL×2 INT×2` 앰버가 되고, 그러면 앰버가 아무 뜻도 없어진다(§6.4 가 막으려는
           바로 그 상태의 다른 얼굴이다). 재계획은 근거가 있을 때만 loop() 로 센다.
        """
        return self._bump(stage, op, mode="enter")

    def loop(self, stage: str, op: str = "") -> bool:
        """그 단계를 **한 번 더** 돌았다(재계획). loops 가 2 이상이 되면 warn."""
        return self._bump(stage, op, mode="loop")

    def fallback(self, stage: str, reason: str) -> bool:
        """그 단계가 폴백했다. kind=bad 이고, 이유가 곧 화면의 작업 설명이 된다.

        §6.4 의 `INT×2` 는 '한 번 해 보고 안 돼서 다른 길로 갔다'는 뜻이다. 그래서
        보통은 enter() 뒤에 이걸 부르게 되고 loops 가 2 가 된다. enter 없이 이것만
        부르면 loops=1 로 남는다 — 한 번 돌았고 그게 폴백이었다는 뜻이다.
        """
        return self._bump(stage, reason or "폴백", mode="fallback")

    def snapshot(self) -> Dict[str, Any]:
        """폰이 그대로 그리는 값. 아무 일도 없었으면 path 가 비고 폰은 '유휴'를 띄운다."""
        return {
            "path": [dict(e) for e in self._path],
            "op": self._op,
            "ms": self._ms(),
        }

    # ── 내부 ──────────────────────────────────────────────────────────────
    def _slot(self, stage: str) -> Optional[Dict[str, Any]]:
        s = _norm_rail_stage(stage)
        if s is None:
            return None
        for e in self._path:
            if e["stage"] == s:
                return e
        e = {"stage": s, "loops": 0, "kind": "ok"}
        self._path.append(e)
        return e

    def _bump(self, stage: str, op: str, mode: str) -> bool:
        e = self._slot(stage)
        if e is None:
            return False
        if self._t0 is None:
            self._t0 = self._clock()
        first = e["loops"] == 0
        if mode == "enter":
            if first:
                e["loops"] = 1
        elif mode == "loop":
            e["loops"] = 2 if first else e["loops"] + 1
        elif mode == "fallback":
            e["loops"] = 1 if first else e["loops"] + 1
            e["kind"] = "bad"
        # 한 번 bad 로 떨어진 단계는 그 턴 안에서 되돌리지 않는다 — 폴백했다는 사실은
        # 뒤에 정상 진입이 있었다고 없어지지 않는다.
        if e["kind"] != "bad" and e["loops"] >= 2:
            e["kind"] = "warn"
        # ⚠ 폴백 이유는 **잠근다.** op 는 한 줄뿐인데 폴백 뒤에도 단계는 계속 흐르므로
        #   (예: 3콜 폴백 → belief_persist) 마지막 것으로 덮으면 "왜 적색인지"가
        #   화면에서 사라진다. 그 턴에서 가장 알아야 할 문장은 폴백 이유다.
        #   다음 loop/fallback 은 덮을 수 있다(더 새로운 분기이므로).
        if op and (mode != "enter" or not self._op_locked):
            self._op = op
            self._op_locked = (mode == "fallback")
        self._changed()
        return True

    def _ms(self) -> int:
        if self._t0 is None:
            return 0
        # ⚠ int() 절삭 금지 — monotonic 부동소수 오차로 612ms 가 611 로 떨어진다.
        return int(round(((self._frozen or self._clock()) - self._t0) * 1000))

    def _changed(self):
        if self._muted or self.on_change is None:
            return
        try:
            self.on_change(self)
        except Exception as e:
            logger.debug("레일 변경 통지 실패(무시): %s", e)


# ─── 본체 trace → 레일 (지금 이 레포에 실제로 있는 훅) ────────────────────────
# MIVIS 본체는 한 턴의 단계를 이미 남기고 있다: app_parts/trace.py `_trace()/_trace_into()` →
# `_session(cid)['turn_trace']` → `_trace_end` 로 `last_turn_trace` 로 이동하고,
# `get_last_turn_trace(cid)` 가 {message, steps:[{stage, ms, dur_ms, summary}]} 로 돌려준다.
# 그래서 **기존 파일을 한 줄도 고치지 않고** 레일을 만들 수 있는 길이 이미 있다.
#
# ⚠ DES 에는 훅이 없다. 이 레포의 Desire 는 belief 추출과 같은 호출 안에서 뽑히고
#   (`_extract_bdi_oneshot` = B→D→I 1콜) 3콜 경로의 `_extract_and_persist_desires` 도
#   trace 를 남기지 않는다. 즉 **지금은 DES 를 켤 근거가 없다.** 아래 TRACE_PENDING 에
#   이름만 미리 매핑해 두었으니, app.py 가 그 단계를 남기기 시작하면 여기 손대지 않아도
#   레일에 DES 가 뜬다. 없는 근거로 칩을 켜지는 않는다 — 그러면 폰에 영원히
#   "정상 3단계"만 뜨고 그건 정보량 0 이다(§6.4 가 금지하는 바로 그 화면).
TRACE_TO_RAIL: Dict[str, str] = {
    "belief_load": "BEL",          # 이번 턴 프롬프트에 belief 주입 (턴 중)
    "belief_extract": "BEL",       # 대화에서 사실 추출 (턴 후 데몬 스레드)
    "belief_persist": "BEL",       # 추출 결과 영속
    "desire_extract": "DES",       # ← 아직 아무도 안 남긴다 (TRACE_PENDING)
    "desire_persist": "DES",       # ← 아직 아무도 안 남긴다 (TRACE_PENDING)
    "intention_load": "INT",       # 활성 의도 주입
    "intention_advance": "INT",    # 의도 진행 기록
    "reconsider": "INT",           # 의도 재숙고 — 재계획/중단/보류가 여기서 난다
}
# 매핑은 해 뒀지만 **현재 코드가 발생시키지 않는** 단계. 테스트가 이 사실을 못 박는다.
TRACE_PENDING: Tuple[str, ...] = ("desire_extract", "desire_persist")
# 레일에 싣지 않는 단계: BDI 가 아니라 배관(수신·LLM·스트리밍·도구·상태기록)이거나,
# 매 턴 무조건 도는 판단(proactive_eval)이라 켜 봐야 분기 정보가 없다.
TRACE_IGNORED: Tuple[str, ...] = (
    "receive", "llm_call", "first_token", "stream", "tools",
    "state_update_ai", "proactive_eval",
)


def rail_from_trace(steps: List[Dict[str, Any]],
                    rail: Optional[BdiRail] = None) -> BdiRail:
    """app.py 의 turn trace 를 레일로 접는다 — **기존 파일을 고치지 않는 유일한 훅**.

    loops 를 올리는 자리는 딱 두 군데다. 단계가 여러 번 찍혔다고 올리지 않는다
    (BdiRail.enter 주석 참고 — 정상 턴도 BEL 을 두 번 지난다):

        ① reconsider 가 '재계획필요'를 냈다        → INT loop  (실제 재계획)
        ② belief_extract 가 같은 턴에 두 번 찍히고
           뒤엣것이 '3콜'이다                       → BEL fallback (1콜 실패 후 폴백)

    ②는 app_parts/bdi_layer.py `_extract_and_persist_beliefs` 의 실제 분기다: 1콜(B→D→I 합치기)이
    실패하면 옛 3콜 경로로 내려앉는다. 처음부터 3콜 설정(single_call=false)이면
    belief_extract 가 한 번뿐이므로 폴백이 아니다 — 그래서 '두 번째'인지를 본다.
    """
    r = rail if rail is not None else BdiRail()
    r.reset()
    r._muted = True                     # 접는 동안 중간 상태를 밖으로 흘리지 않는다
    try:
        seen_belief_extract = False
        last_ms = 0
        for st in steps or []:
            name = str((st or {}).get("stage") or "")
            summary = str((st or {}).get("summary") or "")
            try:
                last_ms = max(last_ms, int((st or {}).get("ms") or 0))
            except Exception:
                pass
            target = TRACE_TO_RAIL.get(name)
            if target is None:
                continue

            if name == "belief_extract":
                if seen_belief_extract and "3콜" in summary:
                    r.fallback("BEL", "B→D→I 1콜 실패 → 3콜 경로로 폴백")
                    continue
                seen_belief_extract = True

            if name == "reconsider" and "재계획" in summary:
                r.loop("INT", summary)
                continue

            r.enter(target, summary)

        # 레일의 ms 는 '이 턴이 얼마나 걸렸나'다. trace 의 누적 ms 가 그 답이다
        # (레일 자체 시계로 재면 trace 를 나중에 넘겨받은 시각이 섞여 들어간다).
        if r._t0 is not None:
            r._t0 = 0.0
            r._frozen = last_ms / 1000.0
    finally:
        r._muted = False
    r._changed()
    return r


# ─── 저장소 ───────────────────────────────────────────────────────────────────
class MetricsStore:
    """cid 별 예산 링버퍼 + 레일 + SSE 로 나갈 이벤트 큐.

    라우트 없이도 완결이다(게이트웨이가 없어도 테스트가 그대로 돈다).
    """

    def __init__(self, state_dir: Optional[Path] = None,
                 clock: Optional[Callable[[], float]] = None,
                 wall: Optional[Callable[[], float]] = None,
                 ring: int = RING_TURNS):
        self._clock = clock or time.monotonic
        self._wall = wall or time.time
        self._ring = int(ring)
        self._state_dir = Path(state_dir) if state_dir else None
        self._lock = threading.RLock()
        self._cids: Dict[str, Dict[str, Any]] = {}
        self._events: List[Tuple[str, Dict[str, Any]]] = []
        self._dropped = 0

    # ── cid 슬롯 ──────────────────────────────────────────────────────────
    def _slot(self, cid: str) -> Dict[str, Any]:
        with self._lock:
            s = self._cids.get(cid)
            if s is None:
                s = {
                    "budget": None,       # 진행 중인 TurnBudget
                    "rail": BdiRail(clock=self._clock,
                                    on_change=lambda r, c=cid: self._on_rail(c, r)),
                    "ring": [],           # 최근 턴 예산(오래된 것이 앞)
                    "audio_seen": False,  # 이 턴에 첫 오디오를 봤는가
                    "answer_ended": False,
                }
                self._cids[cid] = s
                # 통화는 끝나도 슬롯이 남는다(폰이 끝난 뒤에도 목록을 본다).
                # 무한히 쌓이지는 않게 오래된 것부터 버린다.
                while len(self._cids) > MAX_CIDS:
                    self._cids.pop(next(iter(self._cids)))
            return s

    def rail(self, cid: str) -> BdiRail:
        """그 대화의 레일. `rail.enter/loop/fallback` 을 부르면 이벤트가 자동으로 실린다."""
        return self._slot(cid)["rail"]

    def forget(self, cid: str):
        """통화가 끝나고 폰도 다 읽어 간 뒤 정리(선택). 안 불러도 MAX_CIDS 가 막는다."""
        with self._lock:
            self._cids.pop(cid, None)

    # ── 턴 예산 ───────────────────────────────────────────────────────────
    def begin_turn(self, cid: str, turn_id: str,
                   sent_at_ms: Optional[float] = None) -> TurnBudget:
        """새 턴 시작. 앞 턴이 열린 채면 **미완으로 마감해 내보낸다**.

        열린 채 버리면 그 턴은 영원히 화면에 안 뜬다. 부분값이라도 내보내고
        note 로 왜 부분인지 말하는 편이 정직하다.
        """
        s = self._slot(cid)
        with self._lock:
            if s["budget"] is not None and s["budget"].open:
                self._close(cid, "다음 턴이 시작돼 미완으로 마감")
            b = TurnBudget(clock=self._clock, wall=self._wall)
            b.start(turn_id, sent_at_ms)
            s["budget"] = b
            s["audio_seen"] = False
            s["answer_ended"] = False
            s["rail"].reset()
            return b

    def mark(self, cid: str, stage: str, ms: Optional[float] = None) -> bool:
        b = self._slot(cid)["budget"]
        return bool(b and b.mark(stage, ms))

    def report_client(self, cid: str, turn_id: str, **stages) -> bool:
        """폰이 잰 구간을 받아 적는다(stt·play 처럼 서버가 잴 수 없는 것).

        turn_id 가 지금 열린 턴과 다르면 **버린다** — 늦게 온 값을 아무 턴에나 붙이면
        그 턴의 수치가 조용히 오염된다.
        """
        b = self._slot(cid)["budget"]
        if not (b and b.open) or b.turn_id != str(turn_id or ""):
            logger.debug("늦게 온 클라이언트 계측 무시(cid=%s turn=%s)", cid, turn_id)
            return False
        hit = False
        for k, v in stages.items():
            if v is None:
                continue
            hit = b.mark(k, float(v)) or hit
        return hit

    def finish_turn(self, cid: str, note: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._close(cid, note)

    def _close(self, cid: str, note: str = "") -> Optional[Dict[str, Any]]:
        s = self._slot(cid)
        b = s["budget"]
        if b is None or not b.open:
            return None
        rec = b.finish(note)
        s["budget"] = None
        if rec is None:
            return None
        ring = s["ring"]
        ring.append(rec)
        if len(ring) > self._ring:
            del ring[:len(ring) - self._ring]
        self._emit("turn_budget", {"cid": cid, **rec})
        self._append_log(cid, rec)
        return rec

    def recent(self, cid: str, limit: int = DEFAULT_LIMIT) -> List[Dict[str, Any]]:
        """최근 턴 예산(새 것이 앞). 없으면 빈 목록 — 404 로 답하지 않는다.

        '아직 한 턴도 안 돌았다'와 '그런 대화가 없다'를 폰이 구분할 이유가 없고,
        빈 목록이면 폰은 그냥 카드를 숨긴다.
        """
        n = max(1, min(int(limit or DEFAULT_LIMIT), self._ring))
        with self._lock:
            ring = self._cids.get(cid, {}).get("ring") or []
            return [dict(r) for r in reversed(ring[-n:])]

    # ── 통화 이벤트 관찰 (배선 한 곳으로 끝나게) ─────────────────────────
    def observe_event(self, cid: str, kind: str, data: Optional[Dict[str, Any]] = None):
        """CallSession.emit 을 감싸 주면 이것만으로 예산이 채워진다.

        지금 통화 경로에서 **실제로 잴 수 있는 것**은 llm(첫 토큰)과 tts(첫 오디오)뿐이다:
            user_said     → 턴 시작(발신 시각이 없으므로 tx 는 null)
            answer_start  → llm 구간 마감 = 첫 토큰까지
            audio(첫 조각)→ tts 구간 마감 = 첫 오디오까지 → 여기서 턴을 닫는다
            answer_end    → 오디오가 안 올 수도 있으니 표시만 해 둔다
            error/call_ended → 부분값이라도 내보내고 닫는다
        stt 는 폰이 하고(call_session 은 폰이 받아적은 텍스트를 받는다), play 는 폰의
        재생 버퍼라 서버가 관측할 수 없다 → report_client() 로 받아야 채워진다.
        """
        data = data or {}
        if kind == "user_said":
            tid = str(data.get("turn_id") or "")
            b = self._slot(cid)["budget"]
            if b is None or not b.open or b.turn_id != tid:
                self.begin_turn(cid, tid, data.get("sent_at_ms"))
            return
        if kind in ("answer_start", "answer_delta"):
            self.mark(cid, "llm")       # 두 번째부터는 TurnBudget 이 알아서 무시한다
            return
        if kind == "audio":
            s = self._slot(cid)
            if s["audio_seen"]:
                return
            s["audio_seen"] = True
            self.mark(cid, "tts")
            self.finish_turn(cid)
            return
        if kind == "answer_end":
            self._slot(cid)["answer_ended"] = True
            return
        if kind == "error":
            self.finish_turn(cid, "답을 못 만들어 턴이 끊겼다")
            self._slot(cid)["rail"].end()
            return
        if kind == "call_ended":
            self.finish_turn(cid, "통화가 끝나 미완으로 마감")
            self._slot(cid)["rail"].end()
            return

    def ingest_trace(self, cid: str, trace: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """app.get_last_turn_trace(cid) 결과를 레일로. 반환은 그대로 snapshot()."""
        steps = list((trace or {}).get("steps") or [])
        r = rail_from_trace(steps, self._slot(cid)["rail"])
        return r.snapshot()

    # ── SSE 로 나갈 것 ────────────────────────────────────────────────────
    def to_events(self, cid: Optional[str] = None) -> List[Tuple[str, Dict[str, Any]]]:
        """아직 안 나간 이벤트를 **꺼내 간다**(꺼내면 큐에서 사라진다).

        게이트웨이/CallSession 이 이걸 그대로 emit 한다:
            for name, payload in store.to_events(cid): session.emit(name, **payload)
        이름은 turn_budget / bdi_rail 두 가지뿐이다.
        """
        with self._lock:
            if cid is None:
                out, self._events = self._events, []
                return out
            out = [e for e in self._events if e[1].get("cid") == cid]
            self._events = [e for e in self._events if e[1].get("cid") != cid]
            return out

    def _emit(self, name: str, payload: Dict[str, Any]):
        with self._lock:
            if len(self._events) >= MAX_PENDING_EVENTS:
                # CallSession.emit 과 같은 태도 — 계측이 통화를 막지 않는다.
                self._dropped += 1
                if self._dropped in (1, 10, 100):
                    logger.warning("계측 이벤트 적체로 폐기(누적 %d건) — 아무도 to_events() 를 "
                                   "부르지 않고 있다", self._dropped)
                return
            self._events.append((name, payload))

    def _on_rail(self, cid: str, rail: BdiRail):
        self._emit("bdi_rail", {"cid": cid, **rail.snapshot()})

    # ── 사후 분석용 파일 로그 ─────────────────────────────────────────────
    def _append_log(self, cid: str, rec: Dict[str, Any]):
        """턴 예산 한 줄을 JSONL 로 남긴다.

        설계서 §11 미결 4·5 가 요구하는 건 결국 **실측 표본**이다. 화면에만 띄우면
        앱을 끄는 순간 사라지고, 그러면 '첫 오디오까지 몇 ms 인가'를 영원히 추측으로
        답하게 된다. 실패는 전부 삼킨다 — 계측 로그 때문에 통화가 멈추면 본말전도다.
        """
        if self._state_dir is None:
            return
        try:
            d = self._state_dir / "metrics"
            d.mkdir(parents=True, exist_ok=True)
            p = d / "turn_budget.jsonl"
            try:
                if p.exists() and p.stat().st_size > LOG_MAX_BYTES:
                    p.replace(d / "turn_budget.jsonl.1")     # 한 세대만 보관
            except Exception:
                pass
            line = json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                               "cid": cid, **rec}, ensure_ascii=False)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception as e:
            logger.debug("턴 예산 로그 실패(무시): %s", e)


# ─── 게이트웨이 배선 ──────────────────────────────────────────────────────────
def register(api, deps):
    """FastAPI 앱에 계측 라우트를 붙이고, 다른 모듈이 쓸 store 를 돌려준다."""
    try:
        sd = deps.state_dir()
    except Exception as e:
        sd = None
        logger.warning("상태 폴더를 못 얻어 턴 예산 파일 로그를 끈다: %s", e)

    store = MetricsStore(state_dir=sd)
    try:
        deps.registry["metrics"] = store
    except Exception:
        pass

    if not _FASTAPI_OK or api is None:
        # 라우트만 못 붙일 뿐 store 는 멀쩡하다 — SSE 경로는 그대로 산다.
        logger.warning("FastAPI 가 없어 계측 라우트를 붙이지 못했다(store 는 사용 가능)")
        return store

    @api.get("/v1/metrics/turn/{cid}")
    async def metrics_turn(cid: str, request: Request, limit: int = DEFAULT_LIMIT):
        """그 대화의 최근 턴 예산. 기본 20개."""
        deps.auth(request)
        return {
            "ok": True,
            "cid": cid,
            "deadline_ms": DEADLINE_MS,
            "turns": store.recent(cid, limit),
        }

    return store
