"""
예약·반복 작업 — "매일 아침 8시에 브리핑해 줘", "이 상품 2만 원 아래로 떨어지면 알려 줘".

이 파일은 **언제** 돌릴지만 안다(일정 계산·저장·놓친 것 처리·한 번에 하나씩 실행).
**무엇을** 하는지(Claude 가 백그라운드로 웹을 보고 결과를 만든다)와 **어떻게 알리는지**
(선제 발화 엔진 → 말풍선·음성·폰)는 app.py 가 run_fn 으로 넘긴다.

저장은 상태 폴더의 JSON 한 파일이다. state.db 에 넣지 않는 이유: 작업은 스무 개 남짓이고,
장수 연결의 쓰기 락이 다른 저장소 기동을 막은 전례가 있다(state-db-shared-write-lock).

⚠ 백그라운드 실행이다 — 사람이 승인 카드를 볼 수 없다. 그래서 실행 중 파일 쓰기·내려받기·
  구매 같은 승인 필요 동작은 request_approval 이 묻지 않고 거부한다(작업 모드와 같은 규칙).
"""
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

MIN_INTERVAL_MINUTES = 15      # 구독 한도 보호 — 이보다 자주 돌리지 않는다
MAX_TASKS = 20
MISSED_GRACE_HOURS = 6         # 앱이 꺼져 있어 놓친 실행은 이 안이면 켜자마자 한 번 돌린다
_DAYS = "월화수목금토일"


def parse_days(days) -> List[int]:
    """'월,수,금' · '평일' · '주말' · [0,2,4] → 요일 번호(월=0) 목록."""
    if isinstance(days, (list, tuple)):
        out = [int(d) for d in days if str(d).isdigit() and 0 <= int(d) <= 6]
    else:
        s = str(days or "").strip()
        if s in ("매일", "everyday", ""):
            out = list(range(7))
        elif s == "평일":
            out = [0, 1, 2, 3, 4]
        elif s == "주말":
            out = [5, 6]
        else:
            out = [_DAYS.index(ch) for ch in s if ch in _DAYS]
    return sorted(set(out))


def _hm(text: str):
    h, m = str(text or "").strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError
    return h, m


def normalize_schedule(kind: str, time_of_day: str = "", days="", interval_minutes=0, at: str = "") -> Dict[str, Any]:
    """도구 인자 → 저장할 일정. 잘못되면 ValueError(사람이 읽을 문장)."""
    kind = str(kind or "").strip().lower()
    if kind in ("daily", "weekly"):
        try:
            _hm(time_of_day)
        except Exception:
            raise ValueError("time 은 'HH:MM' 형식이어야 합니다(예: '08:00').")
        d = parse_days(days) if kind == "weekly" else list(range(7))
        if not d:
            raise ValueError("days 를 알 수 없습니다(예: '월,수,금' · '평일' · '주말').")
        return {"kind": "weekly" if kind == "weekly" else "daily", "time": time_of_day.strip(), "days": d}
    if kind == "interval":
        try:
            n = int(interval_minutes)
        except Exception:
            raise ValueError("interval_minutes 는 숫자여야 합니다.")
        if n < MIN_INTERVAL_MINUTES:
            raise ValueError("너무 잦습니다 — 최소 %d분 간격입니다(구독 한도 보호)." % MIN_INTERVAL_MINUTES)
        return {"kind": "interval", "minutes": n}
    if kind == "once":
        try:
            when = datetime.strptime(str(at).strip()[:16].replace("T", " "), "%Y-%m-%d %H:%M")
        except Exception:
            raise ValueError("at 은 'YYYY-MM-DD HH:MM' 형식이어야 합니다.")
        return {"kind": "once", "at": when.strftime("%Y-%m-%d %H:%M")}
    raise ValueError("schedule_type 은 daily · weekly · interval · once 중 하나입니다.")


def next_run(sched: Dict[str, Any], after: datetime) -> Optional[datetime]:
    """after **이후** 첫 실행 시각. 다시 돌 일이 없으면 None(한 번짜리가 지난 경우)."""
    k = sched.get("kind")
    if k in ("daily", "weekly"):
        h, m = _hm(sched["time"])
        days = sched.get("days") or list(range(7))
        for i in range(0, 8):
            d = (after + timedelta(days=i)).replace(hour=h, minute=m, second=0, microsecond=0)
            if d > after and d.weekday() in days:
                return d
        return None
    if k == "interval":
        return after + timedelta(minutes=int(sched["minutes"]))
    if k == "once":
        when = datetime.strptime(sched["at"], "%Y-%m-%d %H:%M")
        return when if when > after else None
    return None


def describe(sched: Dict[str, Any]) -> str:
    k = sched.get("kind")
    if k == "daily":
        return "매일 %s" % sched["time"]
    if k == "weekly":
        return "매주 %s %s" % (",".join(_DAYS[d] for d in sched.get("days", [])), sched["time"])
    if k == "interval":
        return "%d분마다" % sched["minutes"]
    if k == "once":
        return "%s 한 번" % sched["at"]
    return "?"


class TaskScheduler:
    """작업 목록을 들고, 때가 되면 run_fn(task) 를 **한 번에 하나씩** 부른다.

    run_fn(task) → (요약 문자열, 알렸는가). 예외는 여기서 잡아 기록만 한다.
    is_busy() 가 True 면(사용자가 대화 중) 1분 뒤로 미룬다 — AI 브라우저를 같이 쓰기 때문이다.
    """

    TICK_SEC = 20

    def __init__(self, path: Path, run_fn: Callable[[Dict[str, Any]], Any],
                 is_busy: Optional[Callable[[], bool]] = None, now: Callable[[], datetime] = datetime.now):
        self.path = Path(path)
        self.run_fn = run_fn
        self.is_busy = is_busy or (lambda: False)
        self.now = now
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running_id: Optional[str] = None
        self.tasks: List[Dict[str, Any]] = self._load()

    # ── 저장 ──────────────────────────────────────────────────────────────
    def _load(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [t for t in data.get("tasks", []) if isinstance(t, dict) and t.get("id")]
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.warning("예약 작업 파일을 읽지 못함(빈 목록으로 시작): %s", e)
            return []

    def _save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"tasks": self.tasks}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    # ── 목록 조작 ─────────────────────────────────────────────────────────
    def add(self, title: str, prompt: str, schedule: Dict[str, Any], notify: str = "always",
            conversation_id: Optional[str] = None, builtin: str = "") -> Dict[str, Any]:
        """builtin: MIVIS 가 직접 관리하는 작업의 종류(예: 'briefing'). 실행기는 프롬프트 대신 이 값을 본다."""
        with self._lock:
            if len(self.tasks) >= MAX_TASKS:
                raise ValueError("예약 작업은 %d개까지입니다. 안 쓰는 것을 지우세요." % MAX_TASKS)
            now = self.now()
            nxt = next_run(schedule, now)
            if nxt is None:
                raise ValueError("그 시각은 이미 지났습니다.")
            t = {"id": uuid.uuid4().hex[:8], "title": str(title or prompt)[:60], "prompt": str(prompt),
                 "schedule": schedule, "notify": "when_condition" if notify == "when_condition" else "always",
                 "conversation_id": conversation_id, "created_at": now.strftime("%Y-%m-%d %H:%M"),
                 "next_run": nxt.strftime("%Y-%m-%d %H:%M"), "last_run": None, "last_result": None,
                 "last_notified": None, "runs": 0, "enabled": True}
            if builtin:
                t["builtin"] = str(builtin)
            self.tasks.append(t)
            self._save()
            return dict(t)

    def reschedule(self, task_id: str, schedule: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """일정만 바꾼다(설정에서 브리핑 시각을 고침). 다음 실행 시각을 새로 잡는다."""
        with self._lock:
            t = next((x for x in self.tasks if x["id"] == str(task_id)), None)
            if t is None:
                return None
            nxt = next_run(schedule, self.now())
            if nxt is None:
                raise ValueError("그 시각은 이미 지났습니다.")
            t["schedule"] = schedule
            t["next_run"] = nxt.strftime("%Y-%m-%d %H:%M")
            self._save()
            return dict(t)

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            n = len(self.tasks)
            self.tasks = [t for t in self.tasks if t["id"] != str(task_id)]
            if len(self.tasks) != n:
                self._save()
                return True
            return False

    def list(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in self.tasks]

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return next((dict(t) for t in self.tasks if t["id"] == str(task_id)), None)

    # ── 실행 ──────────────────────────────────────────────────────────────
    def due(self) -> List[Dict[str, Any]]:
        now = self.now()
        out = []
        with self._lock:
            for t in self.tasks:
                if not t.get("enabled") or not t.get("next_run"):
                    continue
                at = datetime.strptime(t["next_run"], "%Y-%m-%d %H:%M")
                if at <= now:
                    out.append(t)
        return out

    def mark_notified(self, task_id: str) -> None:
        """결과가 실제로 사용자에게 전해졌을 때(발화 엔진이 알려 줄 때) 부른다. 한 번짜리처럼 이미 지워진
        작업이면 아무 일 없다."""
        with self._lock:
            t = next((x for x in self.tasks if x["id"] == str(task_id)), None)
            if t is None:
                return
            t["last_notified"] = self.now().strftime("%Y-%m-%d %H:%M")
            self._save()

    def run_task(self, task_id: str, manual: bool = False) -> Optional[Dict[str, Any]]:
        """지금 돌린다. 끝나면 결과·다음 시각을 기록한다(한 번짜리는 끝나면 지운다)."""
        with self._lock:
            t = next((x for x in self.tasks if x["id"] == str(task_id)), None)
            if t is None or self._running_id:
                return None
            self._running_id = t["id"]
            snapshot = dict(t)
        summary, notified = None, False
        try:
            res = self.run_fn(snapshot)
            if isinstance(res, tuple):
                summary, notified = res[0], bool(res[1])
            else:
                summary = res
        except Exception as e:
            logger.error("예약 작업 실행 실패 %s: %s", task_id, e, exc_info=True)
            summary = "실패: %s" % e
        finally:
            with self._lock:
                self._running_id = None
                t = next((x for x in self.tasks if x["id"] == str(task_id)), None)
                if t is not None:
                    now = self.now()
                    t["last_run"] = now.strftime("%Y-%m-%d %H:%M")
                    t["last_result"] = (str(summary) if summary is not None else "")[:1500]
                    if notified:
                        t["last_notified"] = t["last_run"]
                    t["runs"] = int(t.get("runs") or 0) + 1
                    if not manual or t["schedule"].get("kind") == "once":
                        nxt = next_run(t["schedule"], now)
                        if nxt is None:
                            self.tasks.remove(t)          # 한 번짜리 — 끝
                        else:
                            t["next_run"] = nxt.strftime("%Y-%m-%d %H:%M")
                    self._save()
        return {"summary": summary, "notified": notified}

    def _catch_up(self):
        """앱이 꺼져 있어 놓친 실행: 유예 안이면 곧 한 번 돌게 두고, 너무 오래됐으면 다음으로 넘긴다."""
        now = self.now()
        with self._lock:
            changed = False
            for t in self.tasks:
                # 꺼진 작업은 건너뛴다 — 놓친 1회성 예약은 끄기만 하고 next_run 을 남겨서, 유예를 매 바퀴 보게 된 뒤로
                # 20초마다 같은 조건에 걸려 예약 파일을 다시 썼다(최종 검수).
                if not t.get("next_run") or not t.get("enabled", True):
                    continue
                at = datetime.strptime(t["next_run"], "%Y-%m-%d %H:%M")
                if at < now - timedelta(hours=MISSED_GRACE_HOURS):
                    nxt = next_run(t["schedule"], now)
                    if nxt is None:
                        t["enabled"] = False
                    else:
                        t["next_run"] = nxt.strftime("%Y-%m-%d %H:%M")
                    changed = True
            if changed:
                self._save()

    def tick(self):
        """한 바퀴: 할 일이 있으면 하나 돌린다(바쁘면 1분 미룬다)."""
        # 유예는 기동 때만이 아니라 매 바퀴 — 앱을 켠 채 PC 가 07~21시 절전했다 깨면
        # 08:00 아침 브리핑이 밤 9시에 나갔다(감사). 너무 늦은 것은 다음 시각으로 넘긴다.
        self._catch_up()
        due = self.due()
        if not due:
            return
        if self.is_busy():
            with self._lock:
                later = (self.now() + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")
                for t in due:
                    t["next_run"] = max(t["next_run"], later)
                self._save()
            return
        self.run_task(due[0]["id"])

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._catch_up()
        self._stop.clear()

        def loop():
            while not self._stop.wait(self.TICK_SEC):
                try:
                    self.tick()
                except Exception as e:
                    logger.error("예약 작업 루프 오류: %s", e, exc_info=True)
        self._thread = threading.Thread(target=loop, name="mivis-scheduler", daemon=True)
        self._thread.start()
        logger.info("예약 작업 스케줄러 시작 — %d개", len(self.tasks))

    def stop(self):
        self._stop.set()
