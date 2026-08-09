"""main/bdi/model.py — Intention 데이터 구조 (설계서 §6).

**왜 dataclass 인가.** 지금의 intention 은 `{"action":…, "reason":…, "proactive":bool}`
산문 dict 한 덩어리다. 매 턴 통째로 덮어써지고, 상태도 이력도 없다. 그래서
"이 의도가 아직 살아 있는가" 를 물을 수 없었다 — 물을 대상 자체가 없었으니까.

여기서 만드는 것은 **한 번 시작해서 여러 턴을 건너 살아남는 무언가**다. 그러려면
상태(status)와 그 상태가 왜 바뀌었는지(status_reason)가 필드로 있어야 한다.

이 모듈은 **순수 데이터**다. DB·LLM·스레드를 모르며 import 하지 않는다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "STATUSES", "OPEN_STATUSES", "CLOSED_STATUSES", "SOURCES",
    "VALID_TRANSITIONS", "Intention", "Transition", "is_valid_transition",
]

# ─── 상태 ────────────────────────────────────────────────────────────────────
# active     : 지금 붙들고 있다. 프롬프트에 주입된다.
# suspended  : 붙들고는 있지만 지금 화제가 아니다. **프롬프트에 주입하지 않는다**(§6.4).
# completed  : 목표 달성.
# failed     : 달성 불가로 판정.
# dropped    : 사용자가 명시적으로 그만두게 했다.
STATUSES = ("active", "suspended", "completed", "failed", "dropped")
OPEN_STATUSES = ("active", "suspended")          # 아직 끝나지 않은 것
CLOSED_STATUSES = ("completed", "failed", "dropped")

# tool    : 모델이 대화 중 start_intention 으로 만든 것 (Phase 2~)
# posthoc : 사후 데몬이 추출한 것. **suspended 로만 생성**되어 프롬프트에 안 들어간다(§6.5)
# legacy  : 마이그레이션이 옛 intention:{cid} KV 에서 백필한 것
# manual  : 사용자가 BDI 탭에서 직접 넣은 것
SOURCES = ("tool", "posthoc", "legacy", "manual")

# 허용 전이. 여기 없는 전이는 거부한다 — 닫힌 의도가 되살아나면 sweeper 와
# 재숙고 규칙이 같은 행을 무한히 다시 만지게 된다.
# 재개(resume)는 suspended → active 하나뿐이고, **닫힌 것은 되살리지 않는다**.
VALID_TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    "active":    ("suspended", "completed", "failed", "dropped"),
    "suspended": ("active", "completed", "failed", "dropped"),
    "completed": (),
    "failed":    (),
    "dropped":   (),
}


def is_valid_transition(frm: str, to: str) -> bool:
    """같은 상태로의 전이는 '변화 없음'이라 허용한다(멱등 — ORC-907 계열).
    호출자는 반환값이 True 여도 실제로 행이 바뀌었는지는 store 가 알려준다."""
    if frm == to:
        return True
    return to in VALID_TRANSITIONS.get(frm, ())


# ─── Intention ───────────────────────────────────────────────────────────────
@dataclass
class Intention:
    """여러 턴을 건너 살아남는 하나의 의도.

    필드가 많은 이유는 **판정에 필요한 근거를 전부 행 안에 두기 위해서**다.
    miss_streak·replan_count·suspicious_advance 는 규칙(§9)이 LLM 없이 판단하는 재료고,
    이것들이 행 밖에 있으면 재시작 때 사라져 규칙이 매번 처음부터 다시 센다.
    """

    id: str
    conversation_id: str
    goal: str
    status: str = "active"
    capability: Optional[str] = None
    args: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    done_when: Optional[str] = None
    done_signals: Optional[Dict[str, Any]] = None
    status_reason: Optional[str] = None
    proactive: bool = False
    source: str = "tool"
    priority: int = 0
    miss_streak: int = 0            # 연속으로 '이 의도와 무관해 보인' 턴 수 (§9.2)
    replan_count: int = 0           # 재계획 횟수. 쓰래싱 감지용 (Phase 3 폐기 조건)
    suspicious_advance: int = 0     # 도구 없이 advance 만 부른 횟수 (§10.5)
    created_at: str = ""
    updated_at: str = ""
    last_advanced_at: Optional[str] = None
    closed_at: Optional[str] = None

    # ── 파생 속성 ────────────────────────────────────────────────────────────
    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def injectable(self) -> bool:
        """프롬프트에 주입해도 되는가. **active 만이다**(§6.4).
        suspended 를 주입하면 사용자가 화제를 옮겼는데도 모델이 옛 목표로 끌고 간다."""
        return self.status == "active"

    # ── 직렬화 ───────────────────────────────────────────────────────────────
    @classmethod
    def from_row(cls, row) -> "Intention":
        """sqlite3.Row → Intention. JSON 컬럼은 여기서만 푼다."""
        d = dict(row) if not isinstance(row, dict) else row
        return cls(
            id=d["id"],
            conversation_id=d["conversation_id"],
            goal=d.get("goal") or "",
            status=d.get("status") or "active",
            capability=d.get("capability"),
            args=_loads_obj(d.get("args")),
            reason=d.get("reason") or "",
            done_when=d.get("done_when"),
            done_signals=_loads_obj(d.get("done_signals")) or None,
            status_reason=d.get("status_reason"),
            proactive=bool(d.get("proactive")),
            source=d.get("source") or "tool",
            priority=int(d.get("priority") or 0),
            miss_streak=int(d.get("miss_streak") or 0),
            replan_count=int(d.get("replan_count") or 0),
            suspicious_advance=int(d.get("suspicious_advance") or 0),
            created_at=d.get("created_at") or "",
            updated_at=d.get("updated_at") or "",
            last_advanced_at=d.get("last_advanced_at"),
            closed_at=d.get("closed_at"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_ui(self) -> Dict[str, Any]:
        """BDI 탭이 읽는 형태. **`action` 키를 반드시 포함한다**(ORC-901) —
        패키징된 옛 `bdi_tab.js` 사본 3벌이 `intention.action` 만 읽는다."""
        return {
            "id": self.id,
            "action": self.goal,          # 옛 UI 계약. 절대 이름을 바꾸지 않는다
            "goal": self.goal,
            "reason": self.reason,
            "status": self.status,
            "status_reason": self.status_reason,
            "capability": self.capability,
            "proactive": self.proactive,
            "source": self.source,
            "updated_at": self.updated_at,
        }


@dataclass
class Transition:
    """규칙(§9)이 내놓는 판정. 이유가 없는 전이는 만들지 않는다 —
    `intention_events` 에 왜 바뀌었는지가 남지 않으면 나중에 규칙을 못 고친다."""

    to: str
    reason: str
    trigger: str = "rule"          # tool|rule|agent|sweeper|user|system


def _loads_obj(raw) -> Dict[str, Any]:
    """JSON 컬럼 → dict. 깨진 값은 빈 dict 로 — 저장소 한 행이 상해도 앱이 서지 않는다."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}
