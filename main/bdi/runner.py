"""main/bdi/runner.py — run 당 스레드 + 레지스트리 (설계서 §13).

**왜 스레드인가.** 이 저장소의 긴 작업은 전부 `threading.Thread(daemon=True)` 이고,
취소용 세대번호 패턴(`_tts_gen`)이 이미 있다. asyncio 는 앱 전체가 스레드 기반이라
전역 브리지 비용이 크고, 프로세스 분리는 IPC + PyInstaller spec + 기동 비용을
지금 치를 이유가 없다(같은 인터페이스 뒤의 미래 옵션으로 남긴다).

**절대 어기면 안 되는 것 둘:**

1. **`start()` 는 join 하지 않는다**(ORC-209-a). `start_intention` 툴이 이것을 부르고,
   그 툴은 사용자가 첫 글자를 기다리는 `chat_stream` 루프 안에 있다.
2. **runner 는 발화하지 않는다**(ORC-515). 사용자에게 먼저 닿는 모든 출력은
   `UtteranceDecisionEngine` 을 지난다 — 침묵·쿨다운·dedupe·모드를 이미 구현한
   유일한 병목이다. runner 가 직접 말하면 그 넷이 통째로 우회된다.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["RunHandle", "IntentionRunner"]


@dataclass
class RunHandle:
    run_id: str
    intention_id: str
    conversation_id: str
    gen: int
    cancel: threading.Event = field(default_factory=threading.Event)
    status: str = "running"                 # running | done | failed | cancelled
    started_at: float = field(default_factory=time.monotonic)
    reason: str = ""

    @property
    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started_at) * 1000)


class IntentionRunner:
    """의도를 백그라운드에서 돌린다. cid 당 동시 실행은 기본 1개(ORC-510)."""

    def __init__(self, max_concurrent_runs: int = 1,
                 on_result: Optional[Callable[[RunHandle, Any], None]] = None,
                 emit: Optional[Callable[[str, dict], None]] = None):
        self.max_concurrent_runs = int(max_concurrent_runs)
        self.on_result = on_result
        self.emit = emit or (lambda kind, payload: None)
        self._runs: Dict[str, RunHandle] = {}          # intention_id → handle
        self._lock = threading.RLock()
        self._gen = 0

    # ── 조회 ─────────────────────────────────────────────────────────────────
    def active(self, conversation_id: Optional[str] = None) -> List[RunHandle]:
        with self._lock:
            return [h for h in self._runs.values()
                    if h.status == "running"
                    and (conversation_id is None or h.conversation_id == conversation_id)]

    def is_running(self, intention_id: str) -> bool:
        with self._lock:
            h = self._runs.get(intention_id)
            return bool(h and h.status == "running")

    # ── 시작 ─────────────────────────────────────────────────────────────────
    def start(self, intention, agent, ctx_factory: Callable[[RunHandle], Any]
              ) -> Optional[RunHandle]:
        """스레드를 띄우고 **즉시** 반환한다 (ORC-209-a).

        `ctx_factory` 를 받는 이유: `AgentContext` 는 `should_stop` 으로 이 핸들의
        취소 이벤트를 봐야 하는데, 핸들은 여기서야 만들어진다.
        """
        if self.max_concurrent_runs <= 0:
            logger.info("Runner 비활성(max_concurrent_runs=0) — %s 실행 안 함", intention.id)
            return None
        with self._lock:
            if self.is_running(intention.id):
                return self._runs[intention.id]        # 같은 의도를 두 번 돌리지 않는다
            running = [h for h in self._runs.values()
                       if h.status == "running" and h.conversation_id == intention.conversation_id]
            if len(running) >= self.max_concurrent_runs:
                logger.info("동시 실행 한도(%d) — %s 대기 없이 거절",
                            self.max_concurrent_runs, intention.id)
                return None
            self._gen += 1
            h = RunHandle(run_id="R-%04d" % self._gen, intention_id=intention.id,
                          conversation_id=intention.conversation_id, gen=self._gen)
            self._runs[intention.id] = h

        self.emit("run", {"phase": "start", "run_id": h.run_id,
                          "intention_id": intention.id, "goal": intention.goal})
        threading.Thread(target=self._body, args=(h, intention, agent, ctx_factory),
                         name="bdi-run-%s" % h.run_id, daemon=True).start()
        return h

    def _body(self, h: RunHandle, intention, agent, ctx_factory) -> None:
        result = None
        try:
            ctx = ctx_factory(h)
            result = agent.run(intention.goal, ctx)
            if h.cancel.is_set():
                h.status, h.reason = "cancelled", h.reason or "cancelled"
            else:
                h.status = "done" if getattr(result, "status", "") == "completed" else "failed"
                h.reason = getattr(result, "error", "") or ""
        except Exception as e:
            logger.error("run %s 실패: %s", h.run_id, e, exc_info=True)
            h.status, h.reason = "failed", str(e)[:200]
        finally:
            phase = {"done": "end", "cancelled": "cancelled"}.get(h.status, "failed")
            self.emit("run", {"phase": phase, "run_id": h.run_id,
                              "intention_id": h.intention_id,
                              "summary": (getattr(result, "summary", "") or h.reason)[:120],
                              "elapsed_ms": h.elapsed_ms})
            # 결과 처리(상태 전이·발화 요청)는 **호출자**가 한다 — runner 는 발화하지
            # 않는다(ORC-515). 여기서 예외가 나도 run 정리는 끝나야 한다.
            try:
                if self.on_result:
                    self.on_result(h, result)
            except Exception as e:
                logger.error("run 결과 처리 실패(%s): %s", h.run_id, e, exc_info=True)

    # ── 중단 ─────────────────────────────────────────────────────────────────
    def cancel(self, intention_id: str, reason: str = "user") -> bool:
        """취소 **신호만** 보낸다. 실제 정지는 Agent 가 `should_stop()` 을 볼 때 일어난다.

        스레드를 죽이지 않는 이유: 파이썬에서 스레드 강제 종료는 안전한 방법이 없고,
        도구 실행 중간에 끊으면 DB·파일이 반쯤 쓰인 상태로 남는다. 대신 ORC-511 이
        **모든 도구 호출 사이와 LLM 라운드 사이**에서 검사하도록 강제한다.
        """
        with self._lock:
            h = self._runs.get(intention_id)
            if not h or h.status != "running":
                return False
            h.cancel.set()
            h.reason = reason
        logger.info("run 취소 요청: %s (%s)", h.run_id, reason)
        return True

    def cancel_all(self, reason: str = "shutdown") -> int:
        with self._lock:
            ids = [i for i, h in self._runs.items() if h.status == "running"]
        return sum(1 for i in ids if self.cancel(i, reason))

    def forget(self, intention_id: str, handle: Optional[RunHandle] = None) -> None:
        """등록부에서 뺀다. handle 을 주면 **그 handle 이 아직 등록돼 있을 때만** — 끝난 run 의 정리가 그 사이
        같은 의도로 새로 띄운 run(재계획)을 지우면 등록부에 없는 run 이 돌고 같은 작업이 또 뜬다."""
        with self._lock:
            if handle is None or self._runs.get(intention_id) is handle:
                self._runs.pop(intention_id, None)
