"""main/bdi/tools.py — 의도 도구 (설계서 §7).

**이 파일이 BDI 의 결정면이다.** 지금까지 "BDI 를 쓸 턴인가" 를 판단할 방법이 없어서
매 턴 사후에 추출만 했다. 여기서는 그 판단을 **모델에게 도구로 넘긴다** —
도구를 하나 더 노출하는 비용은 정의 토큰뿐이고, **모델이 부르지 않으면 왕복은 0** 이다.
그래서 별도 분류기가 필요 없다(ORC-201).

**절대 어기면 안 되는 것 셋:**

1. **ORC-209 — 블로킹 금지.** 이 함수들은 `chat_stream` 의 tool_calls 루프 **안에서**
   실행되고, 그 루프는 사용자가 첫 글자를 기다리는 경로다. Store 쓰기 한 번 하고
   즉시 반환한다. Agent 동기 구동·LLM 호출·네트워크 대기는 전부 금지다.
2. **ORC-209-b — "시작했습니다" 이지 "완료했습니다" 가 아니다.** 모델은 이 반환
   문자열을 읽고 사용자에게 말한다. 여기서 완료를 암시하면 **하지도 않은 일을
   했다고 말한다.**
3. **ORC-203 — 인자 검증 실패 시 행을 만들지 말고 안내 문자열을 반환한다.**
   예외가 아니라 문자열인 이유는 `_execute_function` 이 예외를 잡아 뭉개기 때문이고,
   무엇보다 Anthropic 경로가 한때 인자를 항상 빈 dict 로 넘겼기 때문이다(P0-5).
   그 상태에서 검증이 없으면 goal 없는 쓰레기 행이 쌓인다.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["GROUP_ALWAYS", "GROUP_ACTIVE", "MAX_ACTIVE", "register_intention_tools"]

# ORC-202 — 노출 조건은 **active 의도의 유무 하나로만** 갈린다.
GROUP_ALWAYS = "intention"          # start / resume — 진입·재개 경로라 항상 실린다
GROUP_ACTIVE = "intention_active"   # advance / finish / fail / update — active 있을 때만

MAX_ACTIVE = 3                      # ORC-108

# capability enum 의 '해당 없음' 값 (ORC-506-c). 이 값이 오면 미지정과 똑같이 다룬다.
NO_CAPABILITY = "none"

# 의도 도구 자신의 이름들. 근거 판정에서 제외한다 — `advance_intention` 이 돌았다는
# 사실은 그 안에서 모델이 한 주장의 근거가 될 수 없다(자기 참조).
_INTENTION_TOOLS = ("start_intention", "resume_intention", "advance_intention",
                    "finish_intention", "fail_intention", "update_intention")


def _s(v, limit=500) -> str:
    return (str(v).strip() if v is not None else "")[:limit]


def register_intention_tools(llm_client, store, get_cid: Callable[[], Optional[str]],
                             on_change: Optional[Callable[[str], None]] = None,
                             get_turn_tools: Optional[Callable[[], List[str]]] = None,
                             capabilities: Optional[List[str]] = None,
                             start_run: Optional[Callable[[Any], bool]] = None,
                             cancel_run: Optional[Callable[[str], Any]] = None) -> None:
    """의도 도구 6개를 등록한다.

    get_cid  — 지금 턴의 conversation_id 를 돌려주는 콜러블. 인자로 받지 않는 이유는
               모델이 cid 를 지어내는 것을 막기 위해서다(그리고 알 필요도 없다).
    on_change — 상태가 바뀐 뒤 불린다(BDI 탭 라이브 갱신용). 실패해도 무시한다.
    get_turn_tools — **이번 턴에 지금까지 실행된 도구 이름들.** findings 의 근거
               표시에 쓴다(§11.6). 아래 `_evidence` 참조.
    capabilities — 레지스트리가 아는 능력 목록. `capability` 인자를 **enum 으로**
               제한해 오답을 애초에 못 내게 한다(ORC-506-a). 비면 자유 문자열.
    start_run  — capability 가 붙은 의도를 백그라운드로 띄운다. **블로킹하면 안 된다**
               (ORC-209-a) — 이 함수는 첫 토큰 경로 안에서 불린다.
    cancel_run — 중단 신호. `fail_intention`·`update_intention` 이 쓴다.
    """

    def _evidence() -> Optional[str]:
        """이번 턴 findings 에 붙일 근거 도구 이름. 없으면 None.

        **왜 필요한가.** `source_tool` 이 비면 §11.6 이 그 행을 '순수 모델 주장' 으로
        보고 **가장 먼저 축출**한다. 그런데 findings 를 전부 무근거로 두면 모델이
        고른 발견이 단순 도구 호출 로그(breadcrumb)보다 먼저 버려진다 — 가치 순서가
        거꾸로다. 그리고 프롬프트의 `(미확인)` 표시가 모든 줄에 붙어 신호를 잃는다.

        같은 턴에 실제로 도구가 돌았으면 그 이름을 근거로 남긴다. 강한 증거는
        아니지만 "아무 근거 없음" 과 "무언가를 읽고 한 말" 은 분명히 다르다.
        도구가 하나도 안 돌았으면 그것은 정말로 모델의 주장이므로 None 이다.
        """
        if not get_turn_tools:
            return None
        try:
            names = [n for n in (get_turn_tools() or []) if n not in _INTENTION_TOOLS]
        except Exception:
            return None
        return names[-1] if names else None

    def _notify(cid: str) -> None:
        if on_change and cid:
            try:
                on_change(cid)
            except Exception as e:
                logger.debug("의도 변경 알림 실패(무시): %s", e)

    def _resolve(intention_id: str, cid: str):
        """id 를 이 대화의 의도로 푼다. 없으면 (None, 안내문) — ORC-204.

        **다른 대화의 id 를 주면 거부한다.** 모델이 이전 세션에서 본 id 를 그대로
        부르는 일이 실제로 생기고, 그대로 두면 한 대화의 도구 호출이 **다른 탭의
        상태를 바꾼다.**
        """
        it = store.get(intention_id) if intention_id else None
        if it is None or it.conversation_id != cid:
            live = store.active(cid, limit=MAX_ACTIVE)
            if not live:
                return None, "그런 작업이 없습니다. 지금 진행 중인 작업도 없습니다."
            names = ", ".join("%s(%s)" % (x.id, x.goal[:30]) for x in live)
            return None, "그런 작업이 없습니다. 현재 활성: %s" % names
        return it, ""

    # ── start_intention — 항상 노출 ──────────────────────────────────────────
    def start_intention(goal: str = "", capability: str = None, done_when: str = None,
                        done_signals: dict = None, proactive: bool = False,
                        reason: str = "") -> str:
        cid = get_cid()
        if not cid:
            return "지금은 작업을 시작할 수 없습니다(대화 세션 없음)."
        goal = _s(goal)
        if not goal:                                    # ORC-203
            return ("작업을 시작하려면 goal 이 필요합니다. "
                    "무엇을 이루려는지 한 문장으로 goal 에 적어 다시 호출하세요.")
        cap = _s(capability, 60)
        if cap.lower() in (NO_CAPABILITY, "null", "없음"):
            cap = ""                        # ORC-506-c — 'none' 은 미지정과 같다
        it = store.create(
            cid, goal, max_active=MAX_ACTIVE, status="active", source="tool",
            capability=cap or None,
            done_when=_s(done_when) or None,
            done_signals=done_signals if isinstance(done_signals, dict) else None,
            proactive=bool(proactive), reason=_s(reason),
        )
        if it is None:
            return "작업을 시작하지 못했습니다. 이번에는 그냥 답변으로 진행하세요."
        _notify(cid)
        # capability 가 붙었으면 백그라운드 Agent 를 띄운다. **기다리지 않는다**
        # (ORC-209-a) — 여기서 join 하면 사용자는 작업이 끝날 때까지 첫 글자도 못 본다.
        bg = False
        if start_run is not None:
            try:
                bg = bool(start_run(it))
            except Exception as e:
                logger.warning("run 시작 실패(대화로 계속): %s", e)
        # ORC-209-b — 시작이지 완료가 아니다. 모델이 이 문자열을 읽고 사용자에게
        # "다 했어요" 라고 말하는 것을 막는다.
        if bg:
            return ("작업 %s 을(를) **백그라운드에서 시작**했습니다: %s. "
                    "아직 끝나지 않았으니 결과를 말하지 마세요. 이번 답변은 "
                    "'알아보고 있다'는 정도로만 하고 평소 대화를 이어가세요." % (it.id, it.goal))
        return ("작업 %s 을(를) 시작했습니다: %s. "
                "이번 답변은 평소대로 하시고, 진행이 있을 때 advance_intention 을, "
                "다 끝나면 finish_intention 을 호출하세요." % (it.id, it.goal))

    # ── resume_intention — 항상 노출 (ORC-312-a) ─────────────────────────────
    def resume_intention(id: str = "") -> str:
        cid = get_cid()
        if not cid:
            return "지금은 작업을 재개할 수 없습니다(대화 세션 없음)."
        # ORC-312-c — posthoc/legacy 는 목록에 나타나지도 재개되지도 않는다.
        paused = [x for x in store.by_status(cid, "suspended", limit=10)
                  if x.source in ("tool", "manual")]
        wanted = _s(id, 40)
        if not wanted:
            if not paused:
                return "멈춰 둔 작업이 없습니다."
            return ("멈춘 작업: %s. 재개하려면 id 를 지정해 다시 호출하세요."
                    % ", ".join("%s(%s)" % (x.id, x.goal[:40]) for x in paused))
        target = next((x for x in paused if x.id == wanted), None)
        if target is None:
            return ("%s 은(는) 재개할 수 있는 작업이 아닙니다. 멈춘 작업: %s"
                    % (wanted, ", ".join(x.id for x in paused) or "없음"))
        # ORC-311-a — 재개하면 그동안 쌓인 '무관' 카운터를 0 으로 되돌린다.
        # 안 그러면 재개하자마자 규칙이 다시 밀어낸다.
        store.touch(target.id, miss_streak=0)
        if not store.transition(target.id, "active", "사용자 발화로 재개", "tool"):
            return "%s 을(를) 재개하지 못했습니다." % wanted
        _notify(cid)
        return "작업 %s 을(를) 다시 진행 중으로 되돌렸습니다: %s" % (target.id, target.goal)

    # ── advance_intention — active 있을 때만 ─────────────────────────────────
    def advance_intention(id: str = "", note: str = "", findings: list = None) -> str:
        cid = get_cid()
        it, err = _resolve(_s(id, 40), cid)
        if it is None:
            return err
        note = _s(note, 1000)
        # §11.4 쓰기 경로 ① — 모델의 의도적 기록. Phase 4 가 이것을 프롬프트로
        # 읽어 들이기 전까지는 **쌓이기만 한다.** 지금 버리면 Phase 4 가 시작할 때
        # 참고할 과거가 하나도 없다.
        src = _evidence()
        if note:
            store.add_memory(it.id, cid, "decision", note, source_tool=src)
        for f in (findings or [])[:5]:
            t = _s(f, 500)
            if t:
                store.add_memory(it.id, cid, "finding", t, source_tool=src)
        # ORC-311-a — 진전이 있었으니 '무관' 연속 카운터를 끊는다.
        store.touch(it.id, advanced=True, miss_streak=0)
        _notify(cid)
        return "작업 %s 의 진행을 기록했습니다. 계속 진행하세요." % it.id

    # ── finish_intention ─────────────────────────────────────────────────────
    def finish_intention(id: str = "", summary: str = "") -> str:
        cid = get_cid()
        it, err = _resolve(_s(id, 40), cid)
        if it is None:
            return err
        summary = _s(summary, 500)
        if summary:
            store.add_memory(it.id, cid, "artifact", summary)
        if not store.transition(it.id, "completed", summary or "모델이 완료 판정", "tool"):
            return "작업 %s 은(는) 이미 닫혀 있습니다." % it.id
        _notify(cid)
        return "작업 %s 을(를) 완료로 표시했습니다." % it.id

    # ── fail_intention ───────────────────────────────────────────────────────
    def fail_intention(id: str = "", reason: str = "") -> str:
        cid = get_cid()
        it, err = _resolve(_s(id, 40), cid)
        if it is None:
            return err
        reason = _s(reason, 300)
        if not reason:                                  # ORC-203
            return "작업을 실패로 닫으려면 reason 이 필요합니다. 왜 못 했는지 적어 주세요."
        # ORC-512 (b) — 의도가 닫히면 그 run 도 멈춘다. 안 그러면 dropped/failed 인
        # 의도의 Agent 가 계속 돌며 토큰을 쓰고, 끝나서 상태를 되돌리려 든다.
        if cancel_run is not None:
            try:
                cancel_run(it.id)
            except Exception:
                pass
        if not store.transition(it.id, "failed", reason, "tool"):
            return "작업 %s 은(는) 이미 닫혀 있습니다." % it.id
        _notify(cid)
        return "작업 %s 을(를) 실패로 표시했습니다: %s" % (it.id, reason)

    # ── update_intention — 모델이 수행하는 재계획 (§9.5) ─────────────────────
    def update_intention(id: str = "", goal: str = None, capability: str = None,
                         done_when: str = None, done_signals: dict = None) -> str:
        cid = get_cid()
        it, err = _resolve(_s(id, 40), cid)
        if it is None:
            return err
        changed = {k: v for k, v in (
            ("goal", _s(goal) or None),
            ("capability", _s(capability, 60) or None),
            ("done_when", _s(done_when) or None),
            ("done_signals", done_signals if isinstance(done_signals, dict) else None),
        ) if v is not None}
        if not changed:
            return "바꿀 내용이 없습니다. goal·capability·done_when 중 하나 이상을 주세요."
        out = store.update(it.id, trigger="tool",
                           detail="모델 재계획: " + ", ".join(sorted(changed)), **changed)
        if out is None:
            return "작업 %s 을(를) 수정하지 못했습니다." % it.id
        _notify(cid)
        return "작업 %s 의 계획을 수정했습니다: %s" % (out.id, out.goal)

    # ── 등록 ─────────────────────────────────────────────────────────────────
    _obj = lambda props, req: {"type": "object", "properties": props, "required": req}
    _str = lambda d: {"type": "string", "description": d}

    # ORC-506-a — capability 를 **레지스트리에서 런타임 생성한 enum** 으로 제한한다.
    # 스키마가 오답을 애초에 못 내게 막는 것이 1차 방어이고, resolve() 의 폴백이
    # 2차 방어다. 둘 다 필요하다 — 스키마를 안 지키는 모델이 있다.
    # ⚠ enum 이 바뀌면 tools= 해시가 바뀐다. Agent 등록·해제는 payload_baseline
    #   재채취를 요구한다(ORC-R1-b 연동).
    # ⚠ enum 에는 **빠져나갈 값이 반드시 있어야 한다.**
    #   실사용에서 이것 때문에 크게 틀렸다: 등록된 능력이 ['calendar','schedule'] 둘뿐인데
    #   모델이 "Project Jarvis 관련 논문 찾기" 에 `schedule` 을 골랐고, CalendarAgent 가
    #   배정돼 "저는 일정만 봅니다" 로 끝났다. **선택지에 없는 일을 시키면 모델은
    #   생략하지 않고 가장 가까운 것을 고른다.** 자유 문자열이었다면 폴백으로 갔을 것을,
    #   enum 이 오히려 틀린 확신을 만들었다.
    #   그래서 'none' 을 넣고 설명에서 그것을 **기본값처럼** 제시한다(ORC-506-c).
    _cap_schema = _str("담당 전문 능력. **목록에 딱 맞는 것이 없으면 반드시 'none'** 을 "
                       "고르거나 생략하라 — 억지로 비슷한 것을 고르면 엉뚱한 담당자에게 "
                       "넘어가 작업이 실패한다.")
    if capabilities:
        _cap_schema = dict(_cap_schema, enum=sorted(capabilities) + [NO_CAPABILITY])

    llm_client.register_function(
        "start_intention",
        # ⚠ 이 설명이 **유일한 결정면**이다(ORC-201 — 별도 분류기를 두지 않는다).
        #   그래서 문장 하나가 기능 전체를 켜고 끈다.
        #
        #   처음에는 과다 호출을 막으려고 "절대 호출하지 마라" 를 앞세워 적대적으로
        #   썼는데, 실제 앱에서 **호출률이 0% 가 됐다.** 사용자가
        #   "유사한 프로젝트들 찾아봐", "논문 3개만 찾아줘" 라고 해도 안 불렀다.
        #   금지가 앞에 오면 모델은 해당 여부를 따지기 전에 물러선다.
        #
        #   그래서 **언제 부르는지를 먼저**, 사용자가 실제로 쓰는 말투의 예와 함께 쓴다.
        #   금지는 한 문장으로 뒤에 남긴다. 설계서 폐기 조건은 과다 호출(>20%)만
        #   다루지만, 반대편 실패(0%)도 같은 방식으로 재조정한다.
        "사용자가 여러 단계를 거쳐야 하는 일을 시켰을 때 **먼저** 이것을 호출해 그 작업을 "
        "등록한다. 예: '~들이 있는지 찾아봐', '~세 개 찾아줘', '~비교해줘', "
        "'~조사해서 정리해줘' 처럼 검색·수집·비교·정리가 필요한 요청. "
        "도구를 여러 번 써야 할 것 같으면 해당된다. "
        "**이 호출은 답변을 대체하지 않는다** — 등록한 뒤 평소처럼 작업을 이어서 하면 된다. "
        "인사·잡담·한 문장으로 끝나는 질문(시간, 날씨, 단순 사실 확인)에는 호출하지 않는다.",
        _obj({
            "goal": _str("이루려는 것 한 문장. 필수."),
            "capability": _cap_schema,
            "done_when": _str("무엇이 되면 끝인지."),
            "proactive": {"type": "boolean", "description": "끝나면 먼저 알려야 하는가."},
            "reason": _str("왜 이 작업이 필요한지 짧게."),
        }, ["goal"]),
        start_intention, group=GROUP_ALWAYS)

    llm_client.register_function(
        "resume_intention",
        "이전에 멈춰 둔 작업을 다시 진행 상태로 되돌린다. 사용자가 예전 화제로 "
        "돌아온 것 같으면 id 없이 호출해 멈춘 작업 목록을 먼저 확인하라.",
        _obj({"id": _str("재개할 작업 id. 없으면 멈춘 작업 목록을 돌려준다.")}, []),
        resume_intention, group=GROUP_ALWAYS)

    llm_client.register_function(
        "advance_intention",
        "진행 중인 작업이 실제로 한 걸음 나아갔을 때만 호출한다. 이번 발화가 그 작업과 "
        "무관한 잡담이나 단발 질문이면 절대 호출하지 마라 — 무관한 턴에는 아무 것도 "
        "호출하지 않는 것이 맞다.",
        _obj({
            "id": _str("작업 id. 필수."),
            "note": _str("이번에 무엇을 했는지 한 줄."),
            "findings": {"type": "array", "items": {"type": "string"},
                         "description": "알아낸 사실들. 최대 5개."},
        }, ["id"]),
        advance_intention, group=GROUP_ACTIVE)

    llm_client.register_function(
        "finish_intention",
        "작업의 목표가 실제로 달성됐을 때 호출한다. 사용자가 '됐어'·'고마워' 처럼 "
        "마무리하는 말을 했거나, 요청한 결과를 다 내놓았을 때다.",
        _obj({"id": _str("작업 id. 필수."),
              "summary": _str("결과 요약 한두 줄.")}, ["id"]),
        finish_intention, group=GROUP_ACTIVE)

    llm_client.register_function(
        "fail_intention",
        "작업을 더는 할 수 없다고 판단될 때 호출한다(자료가 없다, 권한이 없다 등).",
        _obj({"id": _str("작업 id. 필수."),
              "reason": _str("왜 못 하는지. 필수.")}, ["id", "reason"]),
        fail_intention, group=GROUP_ACTIVE)

    llm_client.register_function(
        "update_intention",
        "사용자가 진행 중인 작업의 방향을 바꿨을 때 호출한다('그거 말고 X로', "
        "'조건을 바꿔서'). 새 작업을 시작하는 게 아니라 기존 작업을 고치는 것이다.",
        _obj({
            "id": _str("작업 id. 필수."),
            "goal": _str("새 목표."),
            "capability": _str("새 능력."),
            "done_when": _str("새 완료 조건."),
        }, ["id"]),
        update_intention, group=GROUP_ACTIVE)

    logger.info("의도 도구 6개 등록 (%s: 2, %s: 4)", GROUP_ALWAYS, GROUP_ACTIVE)
