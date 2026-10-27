"""main/app_parts/trace.py: 한 턴의 처리 흐름 추적 — BDI 탭 흐름도와 단계별 소요 통계.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
import math
import time
from typing import Any, Dict, Optional


class TraceMixin:
    """한 턴의 처리 흐름 추적 — BDI 탭 흐름도와 단계별 소요 통계."""

    # Belief: 대화에서 '사용자에 대한 지속적 사실'을 추출(별도 cheap LLM 호출)→ state_tracker 에
    # 영속 → 다음 턴 system_suffix 로 주입. proactive(Desire/Intention) 위에 얹는 Belief 층.
    # 흐름 추적: 한 턴의 처리 단계를 _last_turn_trace 로 남겨 BDI 탭/흐름도 시각화에 노출.

    # 사용자 메시지 한 턴이 거치는 표준 단계명(흐름도와 trace 가 공유). BDI 탭이 이 순서로 그린다.
    # ⚠ 이 목록은 **현재 아무도 참조하지 않는다**(프런트도 자체 사본을 쓴다).
    #   실제 단계 집합은 _trace()/_trace_into() 호출부의 문자열 리터럴이 정한다.
    #   ORC-702 가 "백엔드가 단계 목록·라벨을 응답에 실어 보낸다"로 바꿀 때까지는
    #   문서용 참고 목록이다 — 새 단계를 넣으면 여기도 같이 갱신한다.
    # ⚠ bdi_tab.js 의 MAIN/BRANCH 와 같은 순서·이름을 유지할 것 (ORC-702 가 이 이중화를
    #   Phase 7 에 없앤다. 그전까지는 여기와 저기 둘 다 고쳐야 화면에 나타난다).
    TRACE_STAGES = [
        "receive", "belief_load", "intention_load", "llm_call", "first_token",
        "stream", "tools", "intention_advance", "state_update_ai",
        "belief_extract", "belief_persist", "reconsider", "proactive_eval",
    ]

    # 단계별 소요(dur_ms) 표본을 몇 턴까지 보관할지. p95 를 뽑으려면 최소 30턴이 필요하다
    # (설계서 ORC-R2-b: 표본 30턴 미만이면 판정 불가).
    TRACE_RING_SIZE = 60

    def _trace_begin(self, conversation_id: str, message: str):
        """이번 턴 추적 시작(해당 세션) — 단계 로그를 새로 연다."""
        self._session(conversation_id)["turn_trace"] = {
            "message": (message or "")[:120],
            "t0": time.monotonic(),
            "t_last": time.monotonic(),   # 직전 단계 시각 — dur_ms 계산용
            "steps": [],
        }

    def _trace_into(self, tr, stage: str, summary: str = ""):
        """지정한 turn dict 에 단계 1건 추가(스레드 안전: list.append 는 CPython 원자적).
        belief 추출 데몬이 _trace_end 이후 도착해도 '자기가 태어난 turn dict'(=last_turn_trace 와
        동일 객체)에 직접 append 하므로 올바른 턴에 들어가고 다른 세션/턴으로 새지 않는다.

        ms   = 턴 시작 이후 **누적**(화면 타임라인용, 기존 의미 유지)
        dur_ms = **직전 단계 대비 델타** = 그 단계가 실제로 쓴 시간. 게이트 판정은 이걸 쓴다.
               int() 절삭은 5ms 예산을 ±20% 로 판정하므로 float 로 남긴다.
        """
        if not tr:
            return
        now = time.monotonic()
        prev = tr.get("t_last") or tr["t0"]
        tr["t_last"] = now
        tr["steps"].append({
            "stage": stage,
            "ms": int((now - tr["t0"]) * 1000),
            "dur_ms": round((now - prev) * 1000, 3),
            "summary": summary,
        })

    def _trace(self, conversation_id: str, stage: str, summary: str = ""):
        """해당 세션의 열린 턴 추적에 단계 1건 추가."""
        self._trace_into(self._session(conversation_id).get("turn_trace"), stage, summary)

    def _trace_end(self, conversation_id: str):
        """해당 세션의 턴 추적 마감 → last_turn_trace 로 참조 이동(BDI 탭이 읽음).

        예전에는 last_turn_trace 를 **매 턴 덮어써** 표본이 항상 1턴이었다. 그러면
        어떤 단계의 p95 도 뽑을 수 없다(설계서 A4). 마감할 때 단계별 dur_ms 를
        링버퍼에 적재해 최근 N턴 표본을 유지한다.
        """
        s = self._session(conversation_id)
        tr = s.get("turn_trace")
        if tr is not None:
            s["last_turn_trace"] = tr
            s["turn_trace"] = None
            ring = s.setdefault("stage_ring", {})
            for st in tr.get("steps") or []:
                name = st.get("stage")
                if not name:
                    continue
                buf = ring.setdefault(name, [])
                buf.append(st.get("dur_ms", 0.0))
                if len(buf) > self.TRACE_RING_SIZE:
                    del buf[:len(buf) - self.TRACE_RING_SIZE]
            # 링버퍼는 **메모리에만** 있어 앱을 끄면 사라진다. 기준선은 30턴 표본을
            # 요구하는데(ORC-R2-b) 그걸 한 세션에 다 채우라고 강요할 이유가 없다.
            # 한 줄로 로그에 남겨 두면 세션을 넘겨 모을 수 있고 사후 분석도 된다.
            # 형식: [turn_timing] cid=… total=…ms stage=dur;stage=dur;…
            try:
                parts = ";".join("%s=%s" % (st.get("stage"), st.get("dur_ms"))
                                 for st in (tr.get("steps") or []) if st.get("stage"))
                self.logger.info("[turn_timing] cid=%s total=%sms %s",
                                 conversation_id,
                                 (tr.get("steps") or [{}])[-1].get("ms", 0), parts)
            except Exception:
                pass

    @staticmethod
    def _percentile(values: list, pct: float) -> Optional[float]:
        """가장 가까운 순위(nearest-rank) p 백분위. 표본이 없으면 None."""
        vals = sorted(v for v in (values or []) if v is not None)
        if not vals:
            return None
        k = max(1, math.ceil(pct / 100.0 * len(vals)))
        return round(vals[min(k, len(vals)) - 1], 3)

    def get_stage_stats(self, conversation_id: str = None) -> Dict[str, Any]:
        """단계별 소요 통계(표본 수·p50·p95). 게이트 판정의 데이터 원천이다.

        get_last_turn_trace 와 **별도 API** 다 — 저쪽은 화면용 1턴 스냅숏이고
        이쪽은 여러 턴 표본이라 수명이 다르다.
        """
        cid = conversation_id or self._active_cid
        ring = (self._session(cid).get("stage_ring") or {}) if cid else {}
        out = {}
        for name, buf in ring.items():
            out[name] = {
                "n": len(buf),
                "p50": self._percentile(buf, 50),
                "p95": self._percentile(buf, 95),
            }
        return {"conversation_id": cid, "ring_size": self.TRACE_RING_SIZE, "stages": out}

    def get_last_turn_trace(self, conversation_id: str = None) -> Dict[str, Any]:
        """해당(없으면 활성) 세션의 최근 턴 흐름 + 여러 턴 통계.

        통계를 여기 함께 싣는 이유: `get_stage_stats` 를 만들어 두고 **어디에도
        연결하지 않아** 화면에서도 스크립트에서도 볼 수 없었다. 지표는 만드는 것이
        아니라 **보이는 것**이 목적이다(ORC-704).
        """
        cid = conversation_id or self._active_cid
        tr = (self._sessions.get(cid, {}) if cid else {}).get("last_turn_trace") or {}
        out = {"message": tr.get("message", ""), "steps": list(tr.get("steps", []))}
        try:
            out["stats"] = self.get_stage_stats(cid)
        except Exception:
            out["stats"] = {}
        return out
