"""main/bdi/sweeper.py — 최후의 청소부 (설계서 §8.3).

**왜 필요한가.** §8.1 의 다른 경로는 전부 누군가가 *행동해야* 닫힌다 — 모델이
`finish_intention` 을 부르거나, 술어가 참이 되거나, 사용자가 "그만" 하거나.
그런데 §8.2 가 지적한 케이스는 **아무도 행동하지 않는다**: 사용자가 딴 데로 돌려
사실상 끝났는데, 모델의 주의는 딴 데 있고 술어는 영원히 거짓이다. 규칙의 강등(suspend)이
1차 회수지만 그것도 못 잡는 잔해가 남는다. 그것을 치우는 것이 여기다.

**이 모듈만이 BDI 에서 LLM 을 쓴다.** 그래서 전부가 비용 억제로 설계돼 있다:

  · cid 당 **한 번에 묶어 1콜** (건마다 부르지 않는다)
  · `min_sweep_interval` 레이트 리밋 (기본 10분)
  · 후보가 없으면 **콜 자체가 없다**
  · 판정은 닫기 아니면 유지뿐 — 재계획 같은 비싼 일은 하지 않는다

그리고 오판은 되돌릴 수 있어야 한다(ORC-305 복구 창) — 잘못 닫은 작업이 영영
사라지면 사용자는 시스템이 자기 일을 지웠다고 느낀다.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# sweeper 가 닫았다는 표시. **`try_recover` 가 이 값으로 자기 소행을 식별한다** —
# 여기와 저기가 갈라지면 오판 복구가 조용히 죽는다(실제로 문구를 바꿨다가 그랬다).
SWEEP_REASON = "sweeper_stale"

__all__ = ["Sweeper", "SWEEP_PROMPT"]

SWEEP_PROMPT = (
    "너는 진행 중이라고 기록된 작업들이 **실제로는 이미 끝났는지** 판정한다.\n"
    "각 작업의 목표·완료조건·최근 기록을 보고, 명백히 끝난 것만 골라라.\n"
    "확신이 없으면 고르지 마라 — **틀리게 닫는 것이 열어 두는 것보다 나쁘다.**\n"
    "출력은 JSON 하나: {\"done\": [{\"id\": \"I-0001\", \"why\": \"한 줄 근거\"}]}\n"
    "끝난 것이 없으면 {\"done\": []} 를 출력해라. 다른 말은 하지 마라.\n"
)


class Sweeper:
    """활성 의도 중 잔해를 골라 닫는다. 레이트 리밋과 후보 없음 조기 반환이 본체다."""

    def __init__(self, store, llm, *, min_idle_hours: float = 6.0,
                 min_interval_minutes: float = 10.0, max_batch: int = 8,
                 recovery_turns: int = 12):
        self.store = store
        self._llm = llm          # 클라이언트 또는 그것을 돌려주는 함수(설정 저장 뒤에도 지금 것을 쓰게)
        self.min_idle_hours = float(min_idle_hours)
        self.min_interval = timedelta(minutes=float(min_interval_minutes))
        self.max_batch = int(max_batch)
        self.recovery_turns = int(recovery_turns)
        self._last_sweep: Dict[str, datetime] = {}

    @property
    def llm(self):
        c = self._llm
        return c() if callable(c) and not hasattr(c, "complete") else c
        self.calls = 0                      # 종료조건 3(턴당 평균 0.1콜 미만) 계측용
        self.sweeps = 0

    # ── 레이트 리밋 ──────────────────────────────────────────────────────────
    def last_sweep_at(self, conversation_id: str) -> Optional[str]:
        """§15.3 — 데몬 동결 감지. 값이 오래 멈춰 있으면 sweeper 가 죽은 것이다."""
        t = self._last_sweep.get(conversation_id)
        return t.isoformat(timespec="seconds") if t else None

    def _due(self, conversation_id: str, now: datetime) -> bool:
        last = self._last_sweep.get(conversation_id)
        return last is None or (now - last) >= self.min_interval

    # ── 본체 ─────────────────────────────────────────────────────────────────
    def sweep(self, conversation_id: str, now: Optional[datetime] = None,
              skip_ids=()) -> Dict[str, Any]:
        """이 대화의 잔해를 한 번 훑는다. 반환은 진단용 dict.

        **콜을 쓰지 않는 조기 반환이 세 개**다 — 레이트 리밋, 후보 없음, LLM 없음.
        평상시에는 이 셋 중 하나에 걸려 비용이 0 이다.

        `skip_ids` — 지금 백그라운드에서 **실제로 돌고 있는** 의도들. 반드시 넘겨야 한다:
        Agent 가 10분짜리 작업을 하는 동안 `last_advanced_at` 은 갱신되지 않으므로,
        빼지 않으면 sweeper 가 **일하고 있는 작업을 잔해로 보고 닫는다.** 그러면 run 은
        ORC-512-a 에 의해 취소되고, 사용자는 멀쩡히 돌던 일이 사라진 것을 본다.
        """
        now = now or datetime.now()
        out = {"cid": conversation_id, "checked": 0, "closed": [], "reason": ""}
        if not (self.store and conversation_id):
            out["reason"] = "no_store"
            return out
        if not self._due(conversation_id, now):
            out["reason"] = "rate_limited"
            return out

        cands = [c for c in self._candidates(conversation_id, now)
                 if c.id not in set(skip_ids or ())]
        out["checked"] = len(cands)
        if not cands:
            # 후보가 없으면 **타임스탬프도 올리지 않는다** — 다음에 진짜 후보가
            # 생겼을 때 10분을 더 기다리게 만들 이유가 없다.
            out["reason"] = "no_candidates"
            return out
        if self.llm is None:
            out["reason"] = "no_llm"
            return out

        self._last_sweep[conversation_id] = now
        self.sweeps += 1
        try:
            picked = self._ask(cands)
        except Exception as e:
            logger.warning("sweeper 판정 실패(무시): %s", e)
            out["reason"] = "llm_failed"
            return out

        known = {c.id for c in cands}
        for item in picked:
            iid = str((item or {}).get("id") or "")
            if iid not in known:
                continue                    # 모델이 지어낸 id 는 무시한다
            why = str((item or {}).get("why") or "")[:200]
            # 표에는 기계 사유, 모델이 쓴 판정문은 이벤트에. status_reason 을
            # 산문으로 채우면 선제 발화가 그걸 '작업 결과' 로 착각한다.
            if self.store.transition(iid, "completed", SWEEP_REASON, "sweeper",
                                     detail=(why or "장기 미진행")):
                out["closed"].append(iid)
        out["reason"] = "swept"
        return out

    def _candidates(self, conversation_id: str, now: datetime) -> List[Any]:
        """오래 만지지 않은 `active` 의도. **백그라운드에서 도는 것은 제외**해야 하지만
        그 판단은 호출자가 한다(runner 를 여기서 알면 계층이 섞인다)."""
        cutoff = (now - timedelta(hours=self.min_idle_hours)).isoformat()
        out = []
        for it in self.store.active(conversation_id, limit=self.max_batch * 2):
            last = it.last_advanced_at or it.updated_at or ""
            if last and last < cutoff:
                out.append(it)
        return out[: self.max_batch]

    def _ask(self, cands: List[Any]) -> List[Dict[str, Any]]:
        """cid 당 **1콜**. 건마다 부르면 이 기능은 켜 두는 순간 비싸진다."""
        rows = []
        for it in cands:
            mem = self.store.memory(it.id, limit=4)
            rows.append({
                "id": it.id,
                "goal": it.goal,
                "done_when": it.done_when or "",
                "recent": [(m.get("text") or "")[:120] for m in mem],
            })
        self.calls += 1
        raw = self.llm.complete(
            system_prompt=SWEEP_PROMPT,
            user_content=json.dumps(rows, ensure_ascii=False),
            max_tokens=300, temperature=0.1,
            # 유령 의도 판정은 JSON 판정일 뿐 캐릭터 말투가 아니다 → 싼 모델.
            model=getattr(self.llm, "aux_model", None))
        return self._parse(raw)

    @staticmethod
    def _parse(raw: Optional[str]) -> List[Dict[str, Any]]:
        """모델 출력에서 done 목록을 꺼낸다. 못 읽으면 **빈 목록** — 못 읽었다고
        아무거나 닫으면 안 된다(ORC-R5: 실패는 '상태 변화 없음')."""
        if not raw:
            return []
        s = str(raw).strip()
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            return []
        try:
            obj = json.loads(m.group(0))
        except Exception:
            return []
        items = obj.get("done") if isinstance(obj, dict) else None
        return [x for x in (items or []) if isinstance(x, dict)]

    # ── ORC-305 복구 창 ──────────────────────────────────────────────────────
    def try_recover(self, conversation_id: str, message: str, topic_overlap) -> Optional[str]:
        """sweeper 가 방금 닫은 의도를 사용자가 다시 언급하면 되살린다.

        `topic_overlap` 을 인자로 받는 이유: 이 모듈이 `policy` 를 import 하면
        순수 함수 계층과 LLM 계층이 서로를 알게 된다. 함수 하나만 받아 온다.
        """
        if not (conversation_id and message):
            return None
        cutoff = (datetime.now() - timedelta(hours=self.min_idle_hours * 4)).isoformat()
        for it in self.store.by_status(conversation_id, "completed", limit=10):
            if (it.status_reason or "") != SWEEP_REASON:
                continue
            if (it.closed_at or "") < cutoff:
                continue                     # 창은 닫혔다
            if topic_overlap(message, it.goal) >= 0.30:
                if self.store.reopen(it.id, "복구 창: 사용자가 다시 언급"):
                    logger.info("sweeper 오판 복구: %s", it.id)
                    return it.id
        return None
