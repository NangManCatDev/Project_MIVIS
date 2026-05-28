"""BeliefState 영속화 — 학생 DB의 bdi_state 테이블에 단일행 JSON 으로 저장/로드.

FastAPI/chat_ui 에 의존하지 않고 sqlite3 connection 을 인자로 받아 순환 import 를 피한다.
직렬화 시 unit_mastery 의 int 키는 JSON 규약상 문자열이 되므로, 복원 시 int 로 환원한다.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from .state import BeliefState

logger = logging.getLogger(__name__)


def belief_to_json(b: BeliefState) -> str:
    data = {
        "current_unit": b.current_unit,
        "units_visited": list(b.units_visited),
        "last_topic": b.last_topic,
        "weak_units": list(b.weak_units),
        "target_grade": b.target_grade,
        "exam_date": b.exam_date,
        # int 키 → str (JSON). 복원 시 int 로 되돌린다.
        "unit_mastery": {str(k): v for k, v in b.unit_mastery.items()},
        "misconceptions": list(b.misconceptions),
        "diagnosed": bool(b.diagnosed),
    }
    return json.dumps(data, ensure_ascii=False)


def belief_from_json(s: Optional[str]) -> BeliefState:
    b = BeliefState()
    if not s:
        return b
    try:
        data = json.loads(s)
    except (json.JSONDecodeError, TypeError):
        logger.warning("belief_data JSON 파싱 실패 — 빈 Belief 반환")
        return b
    b.current_unit = data.get("current_unit")
    b.units_visited = [int(u) for u in (data.get("units_visited") or []) if _is_int(u)]
    b.last_topic = data.get("last_topic")
    b.weak_units = [int(u) for u in (data.get("weak_units") or []) if _is_int(u)]
    b.target_grade = data.get("target_grade")
    b.exam_date = data.get("exam_date")
    b.unit_mastery = {int(k): float(v) for k, v in (data.get("unit_mastery") or {}).items() if _is_int(k)}
    b.misconceptions = list(data.get("misconceptions") or [])
    b.diagnosed = bool(data.get("diagnosed", False))
    return b


def _is_int(v) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, str) and v.strip().lstrip("-").isdigit()


def load_belief(conn) -> Optional[BeliefState]:
    """bdi_state 최신 1행의 belief_data 를 BeliefState 로 복원. 없으면 None."""
    try:
        cur = conn.execute(
            "SELECT belief_data FROM bdi_state ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
    except Exception as e:
        logger.error("Belief 로드 실패: %s", e)
        return None
    if not row:
        return None
    belief_data = row["belief_data"] if hasattr(row, "keys") else row[0]
    if not belief_data:
        return None
    return belief_from_json(belief_data)


def save_belief(conn, b: BeliefState) -> None:
    """단일행 업서트. bdi_state 에 행이 있으면 갱신, 없으면 삽입."""
    now = datetime.now(timezone.utc).isoformat()
    payload = belief_to_json(b)
    try:
        cur = conn.execute("SELECT id FROM bdi_state ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        if row:
            rid = row["id"] if hasattr(row, "keys") else row[0]
            conn.execute(
                "UPDATE bdi_state SET belief_data=?, last_updated=? WHERE id=?",
                (payload, now, rid),
            )
        else:
            conn.execute(
                "INSERT INTO bdi_state (belief_data, desire_data, intention_data, last_updated) "
                "VALUES (?, NULL, NULL, ?)",
                (payload, now),
            )
        conn.commit()
    except Exception as e:
        logger.error("Belief 저장 실패: %s", e)
