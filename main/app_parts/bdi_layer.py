"""main/app_parts/bdi_layer.py: BDI 층 — Belief 추출·영속, Desire·Intention 추출, 의도 저장소·실행기·도구, system_suffix 블록.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
import hashlib
import json
import re
import threading
from datetime import datetime
from typing import Any, Dict, Optional


# "인자를 안 줬다" 와 "None 을 줬다" 를 구분하는 표지. payload_probe 의 tool_exclude 는
# None 이 **유효한 값**(=아무 것도 빼지 않음)이라 기본값으로 쓸 수 없다.
_UNSET = object()


# 도구 이름 → 타임라인에 찍을 한국어 라벨과 갈래.
# 갈래(kind)가 아이콘과 색을 정한다. 모르는 도구는 이름 그대로 'tool' 로 나간다 —
# 새 도구가 추가돼도 타임라인에서 **사라지지는 않는다**(빠뜨려도 안 보이는 것보다 낫다).
_TOOL_LABELS = {
    "list_directory":        ("file", "폴더 열기"),
    "read_file":             ("file", "파일 읽기"),
    "highlight_file_evidence": ("file", "근거 표시"),
    "web_search":            ("web", "웹 검색"),
    "open_web_page":         ("web", "웹 페이지 열기"),
    "navigate_web_page":     ("web", "페이지 이동"),
    "read_web_page":         ("web", "본문 읽기"),
    "highlight_evidence":    ("web", "근거 표시"),
    "play_youtube":          ("web", "영상 재생"),
    "get_today_events":      ("cal", "오늘 일정"),
    "get_week_events":       ("cal", "이번 주 일정"),
    "get_month_events":      ("cal", "이번 달 일정"),
    "get_events_by_range":   ("cal", "기간 일정"),
    "get_upcoming_events":   ("cal", "다음 일정"),
    "get_route_info":        ("map", "길찾기"),
    "get_health_summary":    ("health", "건강 기록"),
    "get_health_day":        ("health", "그날 기록"),
    "start_intention":       ("bdi", "작업 시작"),
    "resume_intention":      ("bdi", "작업 재개"),
    "advance_intention":     ("bdi", "진행 기록"),
    "finish_intention":      ("bdi", "작업 완료"),
    "fail_intention":        ("bdi", "작업 실패"),
    "update_intention":      ("bdi", "계획 수정"),
    # 도구가 아니라 LLM 왕복. 도구를 쓰는 턴은 이 구간이 제일 길다(실측 45~81초 중 대부분).
    "__llm__":               ("llm", "생각하는 중"),
}


def _step_detail(name: str, args: dict) -> str:
    """타임라인 한 줄의 부연. **인자 값 중 사람이 알아볼 것 하나만** 고른다.
    전부 찍으면 줄이 길어져 훑을 수 없고, 아무것도 안 찍으면 '파일 읽기'만 반복돼
    무엇을 읽었는지 모른다 — 지금 화면이 정확히 그 상태다."""
    a = args or {}
    for k in ("url", "path", "query", "goal", "destination", "id"):
        v = a.get(k)
        if v:
            s = str(v)
            return s[:70] + ("…" if len(s) > 70 else "")
    return ""


def _size_hint(n: int) -> str:
    """결과 크기를 한 조각으로. **내용은 담지 않는다**(ORC-403)."""
    if n <= 0:
        return "빈 결과"
    if n < 1024:
        return "%dB" % n
    return "%.1fKB" % (n / 1024.0)


# BDI Belief 추출용 프롬프트(별도 cheap 호출). 캐릭터 말투 금지 — 건조한 사실만, JSON 으로.
BELIEF_EXTRACT_PROMPT = (
    "너는 대화에서 '사용자(선생님)에 대한 지속적 사실'을 뽑아 카테고리로 분류하는 추출기다.\n"
    "기존 사실 목록과 이번 대화 1턴을 보고, 갱신된 사실 목록을 JSON 으로만 출력하라.\n"
    "규칙:\n"
    "(1) 일시적 잡담이 아니라 다음 대화에도 유효한 사실만 남긴다.\n"
    "(2) 최대 4개.\n"
    "(3) 캐릭터 말투 금지 — 건조한 사실 문장.\n"
    "(4) 각 사실에 category 를 정확히 하나 붙인다(아래 중 하나):\n"
    "    - long   : 잘 변하지 않는 장기 사실(전공·직업·지속적 선호·배경지식 수준).\n"
    "    - short  : 지금/최근 맥락의 단기 사실(이번에 하는 작업·당장의 관심).\n"
    "    - relation: 사람·대상·기술/개념 사이의 관계(무엇과 무엇이 연관되는지).\n"
    "    - goal   : 사용자가 이루려는 목표·의도(무엇을 하고 싶어하는지).\n"
    '(5) 출력은 {{"facts": [{{"text": "...", "category": "long"}}, ...]}} 형태의 JSON 만. 다른 텍스트 금지.\n\n'
    "기존 사실: {prev_facts}\n"
    "사용자: {user_message}\n"
    "AI: {ai_response}"
)


# Desire 추출 — BDI 의 D. '사용자가 지금 이루려는 것(목표/욕구)'을 belief 위에서 추론한다.
# belief(사실)와 분리: 사실이 아니라 '향하는 방향'. 응답이 이 목표를 돕도록 다음 턴에 주입한다.
DESIRE_EXTRACT_PROMPT = (
    "너는 대화에서 '사용자(선생님)가 지금 이루려는 목표/욕구'를 추론하는 분석기다.\n"
    "사용자에 대해 파악한 사실, 이번 대화 1턴을 보고 갱신된 목표 목록을 JSON 으로만 출력하라.\n"
    "규칙:\n"
    "(1) 사실의 나열이 아니라 '사용자가 향하는 방향/이루고 싶은 상태'를 적는다.\n"
    "(2) 가장 핵심적인 것 1~2개만(너무 잘게 쪼개지 말 것).\n"
    "(3) 건조한 문장. 캐릭터 말투 금지.\n"
    '(4) 출력은 {{"desires": ["...", "..."]}} 형태의 JSON 만. 다른 텍스트 금지.\n\n'
    "파악한 사실: {facts}\n"
    "기존 목표: {prev_desires}\n"
    "사용자: {user_message}\n"
    "AI: {ai_response}"
)


# Intention 추출 — BDI 의 I. Desire(목표)를 이루기 위해 'AI 가 다음에 할 행동' 하나를 정한다.
# Belief(사실)·Desire(목표)·직전 대화를 보고, 다음 응답에서 취할 가장 적절한 행동 1개와 그 근거.
INTENTION_EXTRACT_PROMPT = (
    "너는 AI 조수가 '다음에 무엇을 할지(의도)'를 정하는 플래너다.\n"
    "사용자에 대해 파악한 사실, 사용자의 목표, 이번 대화 1턴을 보고,\n"
    "그 목표를 돕기 위해 'AI 가 다음 답변에서 취할 가장 적절한 행동' 하나를 정해 JSON 으로만 출력하라.\n"
    "규칙:\n"
    "(1) action 은 AI 가 다음에 할 구체적 행동 1개(예: '커널 구조를 단계별로 설명한다', "
    "'관련 파일을 읽어 핵심을 요약한다', '이해도를 확인하는 질문을 던진다').\n"
    "(2) reason 은 그 행동을 고른 근거(사용자 목표/상황과 연결).\n"
    "(3) proactive 는 그 행동이 '사용자가 묻지 않아도 AI 가 먼저 꺼내야 하는 것'이면 true, 아니면 false.\n"
    "(4) 건조한 문장. 캐릭터 말투 금지.\n"
    '(5) 출력은 {{"action": "...", "reason": "...", "proactive": false}} 형태의 JSON 만. 다른 텍스트 금지.\n\n'
    "파악한 사실: {facts}\n"
    "사용자의 목표: {desires}\n"
    "사용자: {user_message}\n"
    "AI: {ai_response}"
)


# B→D→I 를 **한 번의 호출**로 (설계서 §19.3).
#
# 왜 합치는가 — 실측이 강제했다. 사후 데몬은 턴당 complete() 3회를 쓰는데, 웹 본문이
# 프롬프트에 실리는 턴에서 본 호출과 합쳐 TPM 한도(gpt-4o 기본 30k)를 넘겨
# **429 로 belief 갱신이 통째로 죽었다**(실측 4건). 3콜 → 1콜이면 데몬 비용이 1/3 이
# 되고, 그 예산으로 sweeper 를 감당한다.
#
# 대가: 명시적 연쇄(facts → desires → intention 로 앞 단계 결과를 뒤에 주입)를 잃는다.
# 대신 한 프롬프트 안에서 순서대로 쓰게 해 연쇄의 의도를 문장으로 남긴다.
BDI_ONESHOT_PROMPT = (
    "너는 대화 1턴을 보고 BDI 세 층을 한 번에 추출하는 분석기다.\n"
    "**아래 순서대로** 채워라 — 뒤 항목은 앞 항목 위에서 나온다.\n\n"
    "1) facts  : 사용자(선생님)에 대한 **지속적 사실**. 다음 대화에도 유효한 것만, 최대 4개.\n"
    "            각 사실에 category 를 정확히 하나: \n"
    "            long(잘 안 변하는 장기 사실) / short(지금 맥락의 단기 사실) /\n"
    "            relation(대상 사이의 관계) / goal(이루려는 목표).\n"
    "2) desires: 그 사실 위에서 본 **사용자가 지금 향하는 방향**. 핵심 1~2개.\n"
    "            사실의 나열이 아니라 '이루고 싶은 상태'.\n"
    "3) intention: 그 목표를 돕기 위해 **AI 가 다음 답변에서 취할 행동 하나**.\n"
    "            reason 은 고른 근거, proactive 는 '묻지 않아도 먼저 꺼내야 하는 것'이면 true.\n\n"
    "규칙: 캐릭터 말투 금지(건조한 문장). 아래 JSON 만 출력하고 다른 텍스트는 쓰지 마라.\n"
    '{{"facts":[{{"text":"...","category":"long"}}],'
    '"desires":["..."],'
    '"intention":{{"action":"...","reason":"...","proactive":false}}}}\n\n'
    "기존 사실: {prev_facts}\n"
    "기존 목표: {prev_desires}\n"
    "사용자: {user_message}\n"
    "AI: {ai_response}"
)


class BdiLayerMixin:
    """BDI 층 — Belief 추출·영속, Desire·Intention 추출, 의도 저장소·실행기·도구, system_suffix 블록."""

    # 메모리(belief) 카테고리 — 화면 표시/편집용. BDI 정합적으로 둔다(스크린샷의 장기/단기/
    # 관계도/목표 + 에피소드). 'long' 을 기본값으로(레거시 문자열 사실은 장기기억으로 본다).
    _BELIEF_CATEGORIES = ("long", "short", "relation", "goal", "episode")

    # 사실의 출처. 'ai' 만 자동추출의 재생성 대상이고 나머지는 보존된다.
    #   ai     — belief 추출기가 만든 것. 매 턴 목록 전체가 재생성되므로 밀려날 수 있다.
    #   manual — 사람이 BDI 탭에서 입력.
    #   route  — 사용자가 "여기 기억해줘" 로 남긴 장소·경로.
    #   tool   — 도구가 명시적으로 남긴 사실.
    # manual/route/tool 을 보존하는 곳은 _extract_and_persist_beliefs 의 prev_keep 이다.
    _BELIEF_SOURCES = ("ai", "manual", "route", "tool")

    _BELIEF_KEEP_SOURCES = ("manual", "route", "tool")

    @classmethod
    def _norm_belief_fact(cls, item) -> Optional[Dict[str, Any]]:
        """facts 항목을 {text, category, source} 로 정규화. 문자열(레거시)·dict 둘 다 허용.
        text 가 비면 None(=버림). category 는 화이트리스트, source 는 _BELIEF_SOURCES.

        ⚠ source 화이트리스트에서 빠진 값은 'ai' 로 뭉개진다 = 자동추출이 밀어내도 되는
          것으로 분류된다. 사람이나 시스템이 명시적으로 남긴 사실(route/tool)이 여기
          빠지면 다음 추출 때 조용히 사라진다."""
        if isinstance(item, str):
            text = item.strip()
            return {"text": text, "category": "long", "source": "ai"} if text else None
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if not text:
                return None
            cat = str(item.get("category") or "long").lower()
            if cat not in cls._BELIEF_CATEGORIES:
                cat = "long"
            src = str(item.get("source") or "ai").lower()
            if src not in cls._BELIEF_SOURCES:
                src = "ai"
            return {"text": text, "category": cat, "source": src}
        return None

    def _migrate_belief_kv(self) -> int:
        """belief KV 의 **옛 문자열 스키마**를 dict 로 한 번에 올린다.

        실DB 에 두 세대가 섞여 있었다:
            옛 : {"facts": ["사용자는 리눅스 커널에 …", …]}
            신 : {"facts": [{"text":…, "category":…, "source":…}, …]}
        `_norm_belief_facts` 가 **읽을 때마다** 정규화하지만 저장은 안 해서, 옛 모양이
        영원히 남는다. 그 경로가 도달하는 조건은 "그 대화에서 턴이 또 일어남" 이라
        보관해 둔 대화는 절대 안 온다.

        **문자열 항목만 바꾼다.** dict 는 손대지 않는다 — `_norm_belief_fact` 는 dict
        에 대해서도 모르는 키를 버리고 화이트리스트 밖 category/source 를 뭉갠다.
        멀쩡한 행을 통째로 통과시키면 `source='route'/'tool'` 같은 보존 대상이 'ai' 로
        떨어져 다음 추출 때 조용히 사라질 수 있다.

        여기(앱)에 두는 이유: `ConversationStateTracker._initialize_database` 는 실패 시
        `raise` 하고 그 호출부 전체가 try/except 라, 거기서 던지면 **state_tracker 가
        통째로 None 이 된다** — 스키마 정리하려다 대화 기록을 잃는다.
        """
        tracker = getattr(self, "state_tracker", None)
        conn = getattr(tracker, "conn", None)
        if conn is None:
            return 0
        changed = 0
        gone = 0
        ok = False
        try:
            rows = conn.execute(
                "SELECT key, value FROM session_state"
                " WHERE key = 'beliefs' OR key LIKE 'beliefs:%'").fetchall()
            for r in rows:
                key, raw = r["key"], r["value"]
                try:
                    data = json.loads(raw or "{}") or {}
                except Exception:
                    continue
                facts = data.get("facts")
                if not isinstance(facts, list) or not any(isinstance(f, str) for f in facts):
                    continue                      # 이미 신 스키마 — UPDATE 자체를 안 한다
                data["facts"] = [self._norm_belief_fact(f) if isinstance(f, str) else f
                                 for f in facts]
                data["facts"] = [f for f in data["facts"] if f]
                conn.execute("UPDATE session_state SET value = ? WHERE key = ?",
                             (json.dumps(data, ensure_ascii=False), key))
                changed += 1
            # cid 없는 전역 'beliefs' 키는 멀티세션 이전의 잔재다. 지금 코드로는 만들
            # 수 없고(get/set_beliefs 가 항상 'beliefs:{cid}'), 어느 대화에도 속하지
            # 않아 화면에 뜨지 않는다. 기억 그래프만 이걸 'person:user' 에 붙여
            # **삭제된 대화의 사실이 영원히 남는** 통로가 된다.
            gone = conn.execute("DELETE FROM session_state WHERE key = 'beliefs'").rowcount or 0
            ok = True
        except Exception as e:
            self.logger.warning("belief KV 마이그레이션 실패(무시하고 계속): %s", e)
        finally:
            # ⚠ **트랜잭션을 여기서 반드시 닫는다 — 안 닫으면 앱의 다른 저장소가 전부 막힌다.**
            #
            # `tracker.conn` 은 기본 isolation_level 이라 UPDATE/DELETE 가 나가는 순간
            # 파이썬이 암묵 트랜잭션을 열고, SQLite 는 **한 행도 안 바뀌어도** 그 자리에서
            # 쓰기 락을 잡는다(WAL write lock). 위 DELETE 는 이미 지운 뒤라 거의 항상
            # 0행인데, 옛 코드는 `if changed or gone:` 안에서만 커밋해서 **바로 그 흔한
            # 경우에 락을 쥔 채 기동을 계속했다.**
            #
            # 실측(2026-08-26 17:15): 그 뒤에 열리는 `IntentionStore.purge_old_dropped`
            # 와 `HealthStore.migrate` 가 `BEGIN IMMEDIATE` 에서 각각 busy_timeout 10초를
            # 다 쓰고 'database is locked' 로 죽었다. 그래서 `health_entries` 표가 아예
            # 안 만들어졌고, Health 탭은 앱을 다시 켤 때까지 'no such table' 만 냈다.
            # 락은 한참 뒤 `set_session_start_time` 의 커밋에서야 우연히 풀렸다.
            try:
                if conn.in_transaction:
                    if ok:
                        conn.commit()
                    else:
                        conn.rollback()      # 도중에 깨졌으면 반쪽 변환을 남기지 않는다
            except Exception:
                pass
        if ok and (changed or gone):
            self.logger.info("belief KV 정리: 옛 스키마 %d개 변환, 전역 키 %d개 삭제",
                             changed, gone)
        return changed

    @classmethod
    def _norm_belief_facts(cls, facts) -> list:
        """facts 리스트 전체를 정규화(빈 항목 제거). 항상 dict 리스트를 반환."""
        out = []
        for it in (facts or []):
            n = cls._norm_belief_fact(it)
            if n:
                out.append(n)
        return out

    # system_suffix 를 이루는 블록들. **순서가 의미를 갖는다** —
    #   정적 사실(누구인가) → 세션 사실(belief) → 목표(desire) → 이번 행동(intention)
    #   → 환경(second/usage) → 호칭 규칙. 호칭이 맨 뒤인 이유는 system_suffix 가
    #   시스템 프롬프트 뒤에 붙어 여기가 프롬프트 꼬리 = 가장 최근 지시이기 때문이다.
    # 이 중 BDI 오케스트레이션의 산물은 belief/desire/intention 셋뿐이고,
    # 나머지 넷은 환경 블록이라 BDI 와 무관하게 매 턴 변한다(ORC-R1-d-1).
    SUFFIX_BDI_KEYS = ("belief", "desire", "intention")

    # ORC-R1 의 **판정 축**. belief/desire 를 빼는 것이 핵심이다.
    #
    # 설계서 ORC-R1-d 는 "BDI 기여분(belief+desire+intention)" 을 해시하라고 했지만,
    # 실제 앱 로그를 보고서야 그게 성립할 수 없다는 걸 알았다 — belief·desire 는
    # **이 작업 이전부터** 사후 체인이 매 턴 다시 뽑는 값이라 턴마다 정당하게 바뀐다.
    # 셋을 묶어 해시하면 비활성 턴의 해시도 매 턴 달라져 ORC-R1 이 **영원히 통과할 수
    # 없다.** (합성 테스트는 Stub 이 belief/desire 를 "" 로 줘서 이걸 못 잡았다.)
    #
    # ORC-R1 이 실제로 묻는 것은 *"이번 오케스트레이션 작업이 부하를 늘렸는가"* 이고,
    # 그것이 더한 것은 **의도 블록 하나**다. 그래서 판정은 이 축으로 한다.
    SUFFIX_ORCH_KEYS = ("intention",)

    # ORC-317 — 활성 의도가 여러 개일 때 전체 블록으로 주입할 개수. 나머지는 한 줄.
    ACTIVE_INJECT_FULL = 2

    # ORC-404 — 의도당 주입할 기억 수와 블록 전체의 하드 캡(토큰).
    MEMORY_INJECT_FINDINGS = 6

    MEMORY_INJECT_CRUMBS = 8

    INTENTION_CONTEXT_BUDGET = 800

    def _suffix_blocks(self, conversation_id: str) -> Dict[str, str]:
        """system_suffix 를 이루는 블록을 이름표와 함께 돌려준다(삽입 순서 = 주입 순서)."""
        cid = conversation_id
        return {
            "profile":   self._format_user_profile_block(),
            "belief":    self._format_belief_block(cid) if cid else "",
            "desire":    self._format_desire_block(cid) if cid else "",
            "intention": self._format_intention_block(cid) if cid else "",
            "second":    self._format_second_events_block(),
            "calendar":  self._format_calendar_block(),
            "usage":     (self.usage.summary_for_llm(who=self._user_call())
                          if self.usage else ""),
            "call_rule": self._format_call_name_rule(),
        }

    def payload_probe(self, conversation_id: str = None,
                      tool_exclude=_UNSET, blocks=None) -> Dict[str, Any]:
        """ORC-R1-d 3중 계측. 비활성 턴에서 이 값이 기준선과 같아야 한다.

        프롬프트 축은 **BDI 기여분(belief+desire+intention)만** 해시한다. 환경 블록·
        history·캘린더가 구워진 system_prompt 는 BDI 와 무관하게 매 턴 변해서
        전체를 해시하면 어떤 턴에서도 일치할 수 없다(ORC-R1-d-1).

        `tool_exclude` 를 주지 않으면 **이번 턴에 실제로 노출될 목록**을 스스로 계산한다.
        전체 목록을 재면 활성/비활성이 같은 해시로 나와 ORC-R1-b 가 vacuous 하게
        통과한다 — 재는 대상이 실려 나가는 것과 달라지는 순간 계측은 계측이 아니다.
        """
        cid = conversation_id or self._active_cid
        # ⚠ `blocks` 는 **그 턴에 실제로 나간 것**을 받는다. 여기서 다시 조립하면
        #   턴 도중에 모델이 start_intention 을 부른 경우 *보내지 않은* 의도 블록이
        #   섞여, 비활성 턴인데 BDI 해시가 흔들리는 것으로 보인다. 실측 30턴에서
        #   실제로 그 줄이 나왔다 — ORC-R1 위반이 아니라 **잰 시점이 틀린 것**이었다.
        #   계측은 '지금 상태'가 아니라 '보낸 것'을 재야 한다.
        if blocks is None:
            blocks = self._suffix_blocks(cid) if cid else {}
        prompt_bdi = "".join(blocks.get(k, "") for k in self.SUFFIX_BDI_KEYS)
        prompt_orch = "".join(blocks.get(k, "") for k in self.SUFFIX_ORCH_KEYS)
        from ..bdi.tools import GROUP_ACTIVE
        explicit_exclude = tool_exclude is not _UNSET
        if not explicit_exclude:
            tool_exclude = self._turn_tool_exclude(cid)

        defs = []
        if self.llm_client is not None:
            defs = self.llm_client._defs_for(None, tool_exclude) or []
        tool_names = sorted(d["name"] for d in defs)
        tools_blob = json.dumps(
            sorted(defs, key=lambda d: d["name"]), ensure_ascii=False, sort_keys=True)

        return {
            "conversation_id": cid,
            # ORC-R1 판정 축 — 이번 작업이 더한 것(의도 블록)만.
            "prompt_orch_sha256": hashlib.sha256(prompt_orch.encode("utf-8")).hexdigest(),
            "prompt_orch_len": len(prompt_orch),
            # 참고값 — belief/desire 포함. 매 턴 정당하게 바뀌므로 **판정에 쓰지 않는다**.
            "prompt_bdi_sha256": hashlib.sha256(prompt_bdi.encode("utf-8")).hexdigest(),
            "prompt_bdi_len": len(prompt_bdi),
            "tools_sha256": hashlib.sha256(tools_blob.encode("utf-8")).hexdigest(),
            "tool_count": len(defs),
            "tool_names": tool_names,
            "tool_exclude": list(tool_exclude or ()),
            # ⚠ `tool_exclude` 를 **명시로 받았으면** 그것에서 유도한다. 다시 조회하면
            #   턴 **시작**에 정해진 노출과 턴 **끝**에 조회한 상태가 어긋난다 —
            #   모델이 그 턴에 finish_intention 을 부르면 "도구 6개인데 active=False"
            #   인 줄이 생기고, 기준선 수집기는 그것을 ORC-R1 위반으로 신고한다.
            #   실제로 30턴 실측에서 그 줄이 나왔다. 위반이 아니라 라벨 오류였다.
            "has_active_intention": (GROUP_ACTIVE not in (tool_exclude or ())
                                     if explicit_exclude else self.has_active_intention(cid)),
            # 참고값 — 회귀 판정에 쓰지 않는다(가변으로 알려진 축).
            "payload_tokens": {k: len(v) for k, v in blocks.items()},
            "api_calls": getattr(self.llm_client, "api_calls", None),
        }

    def _format_belief_block(self, conversation_id: str) -> str:
        """다음 턴 system_suffix 로 붙일 belief 블록(해당 세션). 사실만, 말투 지시 없음.
        에피소드(category=episode)도 포함해 '우리가 뭘 했었는지'를 LLM 이 참고하게 한다."""
        if not self.state_tracker:
            return ""
        facts = self._norm_belief_facts(
            (self.state_tracker.get_beliefs(conversation_id) or {}).get("facts"))
        if not facts:
            return ""
        lines = "\n".join("- " + f["text"] for f in facts)
        return ("\n\n[현재 파악한 " + self._user_call() + " 상황]\n" + lines +
                "\n(위 정보는 사실 참고용입니다. 말투·성격은 당신의 캐릭터를 유지하세요.)")

    def _format_desire_block(self, conversation_id: str) -> str:
        """다음 턴 system_suffix 로 붙일 Desire 블록 — 사용자의 목표. 응답이 이 목표를
        돕는 방향이 되게 한다(말투는 캐릭터 유지)."""
        if not self.state_tracker:
            return ""
        items = [d.get("text", "").strip()
                 for d in (self.state_tracker.get_desires(conversation_id) or {}).get("items", [])
                 if d.get("text", "").strip()]
        if not items:
            return ""
        lines = "\n".join("- " + t for t in items)
        return ("\n\n[" + self._with_josa(self._user_call(), "이", "가") + " 지금 이루려는 것]\n" + lines +
                "\n(답변이 이 목표를 향하도록 돕되, 말투·성격은 당신의 캐릭터를 유지하세요.)")

    def _format_intention_block(self, conversation_id: str) -> str:
        """다음 턴 system_suffix 로 붙일 Intention 블록.

        **Phase 2 부터 이 함수는 표만 본다.** 예전에는 `intention:{cid}` KV(사후 추출의
        산문 한 줄)를 읽어 *"위 행동 방향으로 답하라"* 는 명령형으로 붙였다. 그것이
        §2.1 이 진단한 시점 역전의 실체다 — 이미 끝난 턴을 보고 만든 추측을 **다음 턴의
        명령으로** 쓰고 있었다.

        이제는 `active` 의도가 있을 때만, 그것도 서술형으로 붙는다(ORC-316).
        활성이 없으면 **빈 문자열** — 그래서 대부분의 턴에서 BDI 프롬프트 기여분이
        정확히 0 이 된다(ORC-R1).
        """
        return self._format_active_work_block(conversation_id)

    def _format_active_work_block(self, conversation_id: str) -> str:
        """활성 의도 블록 — 서술형 (ORC-316, §10.3).

        **명령형으로 쓰면 안 되는 이유.** "위 행동 방향으로 답하라" 는 무관한 질문에도
        모델을 옛 목표로 끌고 간다. 그런데 "이번 턴이 이 작업의 실행인가" 는 물어서
        알아낼 수 있는 것이 아니다(§10.1). 그래서 **묻지 않고 관찰한다** — 서술만 하고,
        관련 여부는 모델이 `advance_intention` 을 불렀는가로 사후에 읽는다.
        무관한 턴은 도구를 안 부른 것으로 저절로 드러난다.
        """
        store = getattr(self, "intention_store", None)
        if not (store and conversation_id):
            return ""
        try:
            live = store.active(conversation_id, limit=self.ACTIVE_INJECT_FULL + 2)
        except Exception as e:
            self.logger.debug("활성 의도 조회 실패(무시): %s", e)
            return ""
        if not live:
            return ""                      # ORC-R1 — 활성이 없으면 토큰 0

        lines = []
        for it in live[:self.ACTIVE_INJECT_FULL]:      # ORC-317 상위 N개만 전체
            tail = (" · 끝나는 조건: " + it.done_when) if it.done_when else ""
            lines.append("- %s · %s%s" % (it.id, it.goal, tail))
            lines.extend(self._memory_lines(store, it.id))
        for it in live[self.ACTIVE_INJECT_FULL:]:      # 나머지는 한 줄 요약
            lines.append("- %s · %s" % (it.id, it.goal[:40]))
        ids = ", ".join(x.id for x in live)
        body = self._fit_work_lines(lines)
        return ("\n\n[진행 중인 작업]\n" + "\n".join(body) +
                "\n규칙:\n"
                " · 이번 발화가 이 작업의 진행이면 이어서 하고 advance_intention 을 호출한다.\n"
                " · 무관한 질문이면 이 작업을 언급하지 말고 평소대로 답한다. "
                "(그래도 작업은 유지된다)\n"
                " · 작업이 끝났으면 finish_intention 을 호출한다. (id: %s)" % ids)

    # breadcrumb 을 남기지 않는 도구. 의도 도구 자신의 호출을 기억에 적으면
    # "advance 했다" 가 기억으로 쌓여 다음 턴 프롬프트를 자기 참조로 채운다.
    _NO_CRUMB = ("start_intention", "resume_intention", "advance_intention",
                 "finish_intention", "fail_intention", "update_intention")

    def _push_step(self, conversation_id: str, seq: int, phase: str, name: str,
                   args: dict = None, ms: int = 0, result=None) -> None:
        """작업 과정 타임라인 1행 (agent_flow.js).

        **왜 새 경로인가.** 활동 표시가 셋으로 흩어져 있다 — 웹은 agent_browser 탭,
        파일은 agent_files 탭, 상태바는 bdiAct. 한 작업의 흐름을 한 곳에서 볼 수 없고,
        정작 사용자가 보고 있는 채팅 탭은 도구를 쓰는 동안 빈 화면이다(실측 45~81초).
        이 푸시 하나가 **모든 도구의 시작과 끝**을 같은 형식으로 나른다.

        `push_js` 를 쓴다 — `_send` 는 ws 전용이라 pywebview 경로에서 통째로 죽는다.
        실패는 전부 삼킨다: 시각화가 대화를 멈추면 안 된다.
        """
        if not self.gui:
            return
        kind, label = _TOOL_LABELS.get(name, ("tool", name))
        payload = {
            "cid": conversation_id, "id": seq, "phase": phase,
            "kind": kind, "name": name, "label": label,
            "detail": _step_detail(name, args or {}),
        }
        if phase != "start":
            payload["ms"] = int(ms or 0)
            payload["size"] = len(result) if isinstance(result, str) else 0
        try:
            if hasattr(self.gui, "push_js"):
                self.gui.push_js("agentStep", payload)
            elif hasattr(self.gui, "_send"):
                self.gui._send("agentStep", payload)
        except Exception:
            pass

    def _breadcrumb(self, conversation_id: str, name: str, args: dict, result) -> None:
        """도구 호출 한 줄을 활성 의도의 기억에 적는다 (ORC-403).

        **결과 페이로드를 절대 넣지 않는다.** 넣으면 (a) 호출당 15토큰이 수천 토큰이 되고
        (b) 그 내용이 다음 턴 프롬프트로 되돌아와 같은 것을 두 번 싣는다. 남기는 것은
        *무엇을 불렀는가* 와 *결과가 얼마나 컸는가* 뿐이다 — 모델이 "아 그건 이미
        읽었지" 를 알기에는 그것으로 충분하고, 내용이 필요하면 다시 부르면 된다.
        """
        store = getattr(self, "intention_store", None)
        if not (store and conversation_id) or name in self._NO_CRUMB:
            return
        try:
            live = store.active(conversation_id, limit=1)
            if not live:
                return                      # 활성 의도가 없으면 매달 곳이 없다
            # 인자는 **키와 짧은 값**만. 경로·질의어 정도는 남아야 "뭘 읽었는지" 가 된다.
            bits = []
            for k, v in list((args or {}).items())[:3]:
                s = str(v)
                bits.append("%s=%s" % (k, s[:30] + ("…" if len(s) > 30 else "")))
            size = len(result) if isinstance(result, str) else 0
            store.add_memory(live[0].id, conversation_id, "breadcrumb",
                             "%s(%s) → %s" % (name, ", ".join(bits), _size_hint(size)),
                             source_tool=name)
        except Exception as e:
            self.logger.debug("breadcrumb 실패(무시): %s", e)

    def _memory_lines(self, store, intention_id: str) -> list:
        """이 의도에 대해 지금까지 알아낸 것 (ORC-404).

        **이게 없으면 의도는 이름표일 뿐이다.** `chat_stream` 은 도구 호출/결과를
        로컬 messages 에만 쌓고 세션 history 에는 최종 텍스트만 넣는다 — 즉
        *"이전 턴에 뭘 읽었는지"* 가 다음 턴에 **존재하지 않는다**(§11.1).
        raw tool 메시지를 history 에 넣는 것은 불가능하다(ORC-401: 임의 지점 트림 →
        고아 tool 메시지 → API 400). 그래서 의도에 매달아 여기서 다시 꺼낸다.
        """
        out = []
        try:
            notes = store.memory(intention_id, limit=self.MEMORY_INJECT_FINDINGS,
                                 kinds=("decision", "finding", "artifact"))
            crumbs = store.memory(intention_id, limit=self.MEMORY_INJECT_CRUMBS,
                                  kinds=("breadcrumb",))
        except Exception as e:
            self.logger.debug("의도 기억 조회 실패(무시): %s", e)
            return out
        for m in notes:
            # 근거 없는 주장(source_tool=NULL)은 표시를 달리한다 — 모델이 자기
            # 추측을 다음 턴에 사실로 되받는 것을 조금이라도 늦춘다(§11.6).
            mark = "" if m.get("source_tool") else "(미확인) "
            out.append("    · %s%s" % (mark, (m.get("text") or "")[:200]))
        for m in crumbs:
            out.append("    · [%s] %s" % (m.get("source_tool") or "도구",
                                          (m.get("text") or "")[:120]))
        return out

    def _fit_work_lines(self, lines: list) -> list:
        """ORC-404 하드 캡. 넘치면 **breadcrumb → 오래된 finding** 순으로 버린다.

        `goal` 줄(`- I-…`)은 **절대 버리지 않는다.** 목표가 사라지면 그 밑의 단서들이
        무엇에 관한 것인지 알 수 없어져, 토큰만 쓰고 아무것도 알려주지 않는 블록이 된다.
        """
        def cost(rows):
            return sum(len(r) for r in rows) // 3      # 한국어 대략 3자/토큰
        if cost(lines) <= self.INTENTION_CONTEXT_BUDGET:
            return lines
        kept = list(lines)
        for probe in ("    · [",):                     # 1순위: breadcrumb
            for i in range(len(kept) - 1, -1, -1):
                if cost(kept) <= self.INTENTION_CONTEXT_BUDGET:
                    break
                if kept[i].startswith(probe):
                    kept.pop(i)
        for i in range(len(kept) - 1, -1, -1):         # 2순위: 오래된 finding/decision
            if cost(kept) <= self.INTENTION_CONTEXT_BUDGET:
                break
            if kept[i].startswith("    · ") and not kept[i].startswith("- "):
                kept.pop(i)
        return kept

    def has_active_intention(self, conversation_id: str) -> bool:
        """이번 턴에 의도 도구 넷을 노출할지 가르는 **유일한** 조건 (ORC-202).

        `suspended` 의 유무는 여기에 영향을 주지 않는다 — 그것이 `tools=` 해시가
        BDI 상태와 무관하게 유지되는(ORC-R1-b) 조건이다.
        """
        store = getattr(self, "intention_store", None)
        if not (store and conversation_id):
            return False
        try:
            return bool(store.active(conversation_id, limit=1))
        except Exception:
            return False

    def _turn_tool_exclude(self, conversation_id: str):
        """이번 턴에 **빼는** 도구 그룹. 활성 의도가 없으면 의도 도구 넷을 뺀다.

        화이트리스트가 아니라 빼기인 이유는 `_defs_for` 주석에 있다 — 화이트리스트로
        쓰면 나중에 등록된 새 그룹이 일반 대화에서 조용히 사라진다.
        """
        from ..bdi.tools import GROUP_ACTIVE
        return None if self.has_active_intention(conversation_id) else (GROUP_ACTIVE,)

    def _extract_beliefs_async(self, conversation_id: str, user_message: str, ai_response: str):
        """belief 추출을 별도 데몬 스레드에서(턴 비차단). 해당 세션 belief 에만 쓴다(격리)."""
        if not (self.state_tracker and self.llm_client):
            return
        bcfg = (self.config.get("proactive", {}) or {}).get("belief", {}) or {}
        if not bcfg.get("enabled", True):
            return
        # 이번 턴의 trace dict 를 캡처해 데몬에 넘긴다 — _trace_end 이후 늦게 와도
        # 같은 dict(=last_turn_trace)에 belief_extract/persist 단계가 들어가게.
        tr = self._session(conversation_id).get("turn_trace")
        threading.Thread(
            target=self._extract_and_persist_beliefs,
            args=(conversation_id, user_message, ai_response, tr),
            daemon=True,
        ).start()

    def _extract_and_persist_beliefs(self, conversation_id: str, user_message: str,
                                     ai_response: str, tr=None):
        """이번 턴 대화에서 지속적 사용자 사실을 뽑아 해당 세션 belief 를 갱신·영속(최대 4개).
        history/few-shot/도구 없는 cheap complete() 호출이라 페르소나/대화기록을 오염시키지 않는다.
        belief 는 conversation_id 키로만 읽고 써서 다른 세션으로 새지 않는다(격리)."""
        try:
            prev = self.state_tracker.get_beliefs(conversation_id) or {}
            prev_all = self._norm_belief_facts(prev.get("facts"))
            # 사람·시스템이 명시적으로 남긴 항목(manual/route/tool)은 자동추출이
            # 건드리지 않는다(보존). LLM 에는 ai 항목만 '기존 사실'로 보여줘 그 위에서
            # 갱신하게 한다 — 보존 항목을 prev_ai 에 넣으면 재생성 대상이 되어
            # 원래 문제로 되돌아간다.
            prev_keep = [f for f in prev_all
                         if f["source"] in self._BELIEF_KEEP_SOURCES]
            # 기존 ai 사실은 {text,category} 로 줘서 LLM 이 분류 맥락을 이어가게 한다.
            prev_ai = [{"text": f["text"], "category": f["category"]}
                       for f in prev_all if f["source"] == "ai"]
            # 재숙고 신호 5 는 desire 의 **변화**를 본다 — 추출이 덮어쓰기 전에 읽어 둔다.
            prev_desire = {(d or {}).get("text", "") for d in
                           (self.state_tracker.get_desires(conversation_id) or {}).get("items", [])}

            # §19.3 — 기본은 **1콜**. 3콜은 TPM 한도를 넘겨 429 로 belief 갱신을
            # 통째로 죽였다(실측). 합치기가 실패하면 옛 3콜 경로로 폴백한다.
            single = ((self.config.get("proactive", {}) or {}).get("bdi", {}) or {}) \
                .get("single_call", True)
            facts = None
            if single:
                self._trace_into(tr, "belief_extract", "B→D→I 1콜 추출")
                try:
                    facts = self._extract_bdi_oneshot(
                        conversation_id, prev_ai, sorted(prev_desire),
                        user_message, ai_response)
                except Exception as e:
                    self.logger.debug("1콜 추출 실패, 3콜로 폴백: %s", e)
                if facts is None:
                    self.logger.info("B→D→I 1콜 실패 — 3콜 경로로 폴백")

            if facts is None:
                self._trace_into(tr, "belief_extract", "사실 추출 호출(3콜)")
                prompt = BELIEF_EXTRACT_PROMPT.format(
                    prev_facts=json.dumps(prev_ai, ensure_ascii=False),
                    user_message=(user_message or "")[:1000],
                    ai_response=(ai_response or "")[:1000],
                )
                raw = self.llm_client.complete(
                    system_prompt=prompt,
                    user_content="갱신된 사실 목록을 JSON 으로만 출력하세요.",
                model=getattr(self.llm_client, "aux_model", None),
                    max_tokens=220,    # category 가 늘어 토큰 여유를 준다.
                    temperature=0.2,
                )
                facts = self._parse_belief_facts(raw)
                single = False        # 아래에서 D·I 를 이어서 뽑아야 한다
            if facts is None:
                return   # 파싱 실패 → 기존 belief 유지(덮어쓰지 않음)
            # 새 ai 항목(최대 4개, LLM 이 분류한 category 그대로) + 보존 항목(manual/route/tool).
            new_ai = facts[:4]    # _parse_belief_facts 가 이미 {text,category,source=ai} 로 정규화
            merged = prev_keep + new_ai
            turn = int(prev.get("turn") or 0) + 1
            beliefs = {"facts": merged, "updated_at": datetime.now().isoformat(), "turn": turn}
            self.state_tracker.set_beliefs(conversation_id, beliefs)
            self._trace_into(tr, "belief_persist", "belief %d개 저장" % len(beliefs["facts"]))
            # 1콜 경로는 D·I 를 이미 저장했다. 3콜 경로일 때만 이어서 뽑는다.
            if single:
                desire_items = (self.state_tracker.get_desires(conversation_id) or {}).get("items")
            else:
                desire_items = self._extract_and_persist_desires(
                    conversation_id, merged, user_message, ai_response)
                self._extract_and_persist_intention(
                    conversation_id, merged, desire_items, user_message, ai_response)
            # 재숙고 — 활성 의도를 계속 붙들 것인가 (§9). **LLM 을 부르지 않는다.**
            # belief/desire 갱신 뒤에 두는 이유: 신호 4·5 가 그 변화를 재료로 쓴다.
            self._reconsider_intentions(
                conversation_id, user_message, tr,
                prev_facts=prev_all, new_facts=merged,
                prev_desire=prev_desire,
                new_desire={(d or {}).get("text", "") for d in (desire_items or [])})
            # BDI 탭 라이브 갱신 푸시(belief+desire+intention 갱신 후 한 번에).
            self._push_bdi_update(conversation_id)
        except Exception as e:
            # B→D→I 사슬 전체가 이 try 안에 있다 — 여기서 죽으면 belief·desire·intention 이
            # 함께 멈추고, 그 상태가 다음 턴에도 반복된다. debug 로 두면 아무도 못 본다.
            self.logger.warning("belief 추출 실패(이번 턴 B→D→I 건너뜀): %s", e, exc_info=True)

    # belief 사실 중 '목표' 로 볼 카테고리. 신호 4 는 이것만 본다 — 전체 사실을 보면
    # 취향·환경 같은 잡음이 매 턴 바뀌어 재계획이 끝없이 발화한다.
    _GOAL_CATEGORIES = ("goal", "plan", "task")

    def _reconsider_intentions(self, conversation_id: str, user_message: str, tr=None,
                               *, prev_facts=None, new_facts=None,
                               prev_desire=None, new_desire=None) -> None:
        """활성/멈춘 의도를 재숙고한다 (설계서 §9). **LLM 을 한 번도 부르지 않는다.**

        여기가 §8.2 가 말한 "완료 판정으로는 안 풀리는 케이스" 의 답이다 — 사용자가
        딴 데로 돌려 사실상 끝난 의도는 아무도 닫아 주지 않으므로, 규칙이 **강등**한다.
        최악의 오판이라도 손해는 "탭에 회색으로 남음" 뿐이다(§6.4).

        실패는 전부 삼킨다(ORC-R5) — 재숙고가 죽어서 B→D→I 사슬을 멈추면 안 된다.
        """
        store = getattr(self, "intention_store", None)
        if not (store and conversation_id):
            return
        try:
            from ..bdi import policy

            def goals_of(facts):
                return {f.get("text", "") for f in (facts or [])
                        if f.get("category") in self._GOAL_CATEGORIES}

            turn = policy.TurnContext(
                user_message=user_message or "",
                tools_called=set(self._session(conversation_id).get("turn_tools") or []),
                belief_goals=goals_of(new_facts),
                prev_belief_goals=goals_of(prev_facts),
                desire_items=set(new_desire or ()),
                prev_desire_items=set(prev_desire or ()),
            )

            acted = []
            # ORC-305 복구 창 — sweeper 가 잘못 닫은 것을 되살리는 일은 **재숙고보다
            # 먼저** 봐야 한다. 나중에 보면 그 턴의 재숙고가 이미 다른 의도를 밀어낸
            # 뒤라 사용자 눈에는 "되살아났다가 바로 사라진" 것으로 보인다.
            sw = getattr(self, "sweeper", None)
            from ..bdi.tools import MAX_ACTIVE

            def _has_room() -> bool:
                return len(store.active(conversation_id, limit=MAX_ACTIVE)) < MAX_ACTIVE

            def _rerun(iid: str) -> None:
                # 되살린 의도의 run 을 띄운다 — 예전엔 재개·복구가 상태만 active 로 올리고 run 을 안 띄워,
                # 모델은 '진행 중'으로 주입된 상태만 보고 "준비 중"이라고만 답했다(감사). capability 가 없으면
                # start_intention_run 이 스스로 False 를 돌려준다.
                try:
                    it2 = store.get(iid)
                    if it2 is not None:
                        self.start_intention_run(it2)
                except Exception as e:
                    self.logger.debug("재개한 의도 run 시작 실패(무시): %s", e)

            # 한도(ORC-108)가 차 있으면 이번 턴엔 복구 창을 쓰지 않는다 — reopen 은 한도를 보지 않는다.
            if sw and _has_room():
                try:
                    rid = sw.try_recover(conversation_id, user_message or "",
                                         policy.topic_overlap)
                    if rid:
                        acted.append("%s→복구" % rid)
                        _rerun(rid)
                except Exception as e:
                    self.logger.debug("복구 창 실패(무시): %s", e)

            for it in store.active(conversation_id, limit=self.ACTIVE_INJECT_FULL + 2):
                # ORC-306 — done_signals 평가는 **재숙고 직전**에. 참이면 LLM 없이 닫는다.
                if policy.evaluate_done_signals(
                        it, turn, store.memory(it.id, limit=20),
                        tool_calls_lifetime=self._lifetime_tools(store, it.id),
                        advance_count=self._advance_count(store, it.id)):
                    store.transition(it.id, "completed", "done_signals 충족", "rule")
                    acted.append("%s→완료(술어)" % it.id)
                    continue

                d = policy.should_reconsider(it, turn)
                if d.miss_streak != it.miss_streak:
                    store.touch(it.id, miss_streak=d.miss_streak)
                if d.action == "DROP":
                    store.transition(it.id, "dropped", d.reason, "rule")
                    acted.append("%s→중단" % it.id)
                elif d.action == "SUSPEND":
                    store.transition(it.id, "suspended", d.reason, "rule")
                    acted.append("%s→보류" % it.id)
                elif d.action == "NEEDS_REPLAN":
                    # **여기서 LLM 재계획을 돌리지 않는다.** 대부분은 사용자가 "그거 말고
                    # X" 라고 말한 그 턴에 모델이 update_intention 을 이미 불렀다(§9.5).
                    # 데몬 재계획은 '사용자가 말하지 않은 변화' 용이고 Phase 6 이후다.
                    # 지금은 사실만 기록한다 — 쓰래싱 여부를 먼저 재기 위해서.
                    store.touch(it.id, replanned=True)
                    acted.append("%s→재계획필요(%s)" % (it.id, d.reason))

            # 재개 (ORC-312 경로 1·2). 경로 3(모델의 resume_intention)은 도구 쪽이다.
            # 후보 전체를 한 번에 넘긴다 — 하나씩 판정하면 "아까 그거 계속" 같은
            # 패턴이 **아무 의도에나** 참이 되어 엉뚱한 작업이 되살아난다.
            cands = [x for x in store.by_status(conversation_id, "suspended", limit=10)
                     if x.source in ("tool", "manual")]          # ORC-312-c
            target = policy.pick_resume_target(cands, user_message or "")
            if target is not None and _has_room():
                store.touch(target.id, miss_streak=0)            # ORC-311-a
                if store.transition(target.id, "active", "주제 복귀", "rule"):
                    acted.append("%s→재개" % target.id)
                    _rerun(target.id)

            # Sweeper — 규칙이 못 잡은 잔해를 치운다(§8.3). 재숙고 **뒤**에 둔다:
            # 이번 턴에 진행이 있었다면 그것이 먼저 반영돼야 sweeper 가 방금 만진
            # 의도를 잔해로 오인하지 않는다.
            # 평상시에는 레이트 리밋·후보 없음에 걸려 **LLM 콜이 0**이다.
            if sw:
                try:
                    runner = getattr(self, "intention_runner", None)
                    busy = [h.intention_id for h in runner.active(conversation_id)] if runner else []
                    r = sw.sweep(conversation_id, skip_ids=busy)
                    if r.get("closed"):
                        acted.append("sweeper→완료 %s" % ",".join(r["closed"]))
                except Exception as e:
                    self.logger.debug("sweep 실패(무시): %s", e)

            self._trace_into(tr, "reconsider",
                             ", ".join(acted) if acted else "변화 없음")
        except Exception as e:
            self.logger.debug("재숙고 실패(무시): %s", e, exc_info=True)

    @staticmethod
    def _lifetime_tools(store, intention_id: str) -> set:
        """이 의도 수명 중 호출된 도구 이름 (ORC-306-a-1 — policy 는 DB 를 모른다)."""
        return {(m.get("source_tool") or "") for m in store.memory(intention_id, limit=100)
                if m.get("source_tool")}

    @staticmethod
    def _advance_count(store, intention_id: str) -> int:
        """advance 호출 횟수. 기억의 decision 항목 수로 센다."""
        return sum(1 for m in store.memory(intention_id, limit=100)
                   if m.get("kind") == "decision")

    def _persist_desires(self, conversation_id: str, items: list):
        """Desire 저장 — 1콜 경로와 3콜 경로가 **같은 코드**를 쓴다.
        두 경로가 각자 저장하면 turn 계산이나 상한(2개)이 언젠가 갈라진다."""
        prev = self.state_tracker.get_desires(conversation_id) or {}
        desires = {"items": items[:2], "updated_at": datetime.now().isoformat(),
                   "turn": int(prev.get("turn") or 0) + 1}
        self.state_tracker.set_desires(conversation_id, desires)
        return desires["items"]

    def _persist_intention(self, conversation_id: str, parsed: dict):
        """Intention(사후 추출) 저장. **표가 아니라 KV** 에 쓴다(ORC-107-a) —
        set_intention 이 Store 로 위임되고, 활성 의도가 있으면 그쪽이 정본이다(ORC-902-a)."""
        turn = int((self.state_tracker.get_intention(conversation_id) or {}).get("turn") or 0) + 1
        parsed["updated_at"] = datetime.now().isoformat()
        parsed["turn"] = turn
        self.state_tracker.set_intention(conversation_id, parsed)

    def _extract_bdi_oneshot(self, conversation_id: str, prev_ai: list, prev_desires: list,
                             user_message: str, ai_response: str):
        """B→D→I 를 **한 번의 호출**로 (§19.3). 반환: facts 리스트 또는 None(실패).

        None 이면 호출자가 3콜 경로로 폴백한다 — 합치기가 실패했다고 BDI 전체가
        멈추면 안 된다. 되돌릴 수 있어야 켤 수 있다.
        """
        prompt = BDI_ONESHOT_PROMPT.format(
            prev_facts=json.dumps(prev_ai, ensure_ascii=False),
            prev_desires=json.dumps(prev_desires, ensure_ascii=False),
            user_message=(user_message or "")[:1000],
            ai_response=(ai_response or "")[:1000],
        )
        raw = self.llm_client.complete(
            system_prompt=prompt,
            user_content="세 층을 JSON 하나로만 출력하세요.",
            model=getattr(self.llm_client, "aux_model", None),
            max_tokens=520,          # 세 층을 한 번에 담아야 한다(3콜 합 560 보다 약간 적게)
            temperature=0.2,
        )
        obj = self._parse_json_object(raw)
        if not obj:
            return None
        facts = self._parse_belief_facts(json.dumps({"facts": obj.get("facts") or []},
                                                    ensure_ascii=False))
        if facts is None:
            return None
        # desire·intention 은 **있으면** 저장한다. 하나가 비어도 facts 는 살린다 —
        # 세 층을 한 호출에 묶은 대가로 부분 실패가 생기는데, 그때 전부 버리면
        # 합치기 전보다 나빠진다.
        items = obj.get("desires")
        if isinstance(items, list) and items:
            self._persist_desires(conversation_id,
                                  [{"text": str(x)[:200]} for x in items if str(x).strip()])
        intent = obj.get("intention")
        if isinstance(intent, dict) and str(intent.get("action") or "").strip():
            self._persist_intention(conversation_id, {
                "action": str(intent.get("action"))[:300],
                "reason": str(intent.get("reason") or "")[:300],
                "proactive": bool(intent.get("proactive")),
            })
        return facts

    @staticmethod
    def _parse_json_object(raw):
        """모델 출력에서 JSON 객체 하나를 꺼낸다. 못 읽으면 None."""
        if not raw:
            return None
        s = str(raw).strip()
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            return None
        try:
            v = json.loads(m.group(0))
            return v if isinstance(v, dict) else None
        except Exception:
            return None

    def _extract_and_persist_desires(self, conversation_id: str, facts: list,
                                     user_message: str, ai_response: str):
        """Belief(사실) 위에서 Desire(사용자가 이루려는 것)를 추론해 해당 세션에 영속.
        belief 의 goal 카테고리는 이미 목표 신호이므로 입력 사실에 포함해 일관성을 높인다.
        실패해도 조용히 넘어간다(부가 정보 — 응답 동작엔 영향 없음)."""
        try:
            prev = self.state_tracker.get_desires(conversation_id) or {}
            prev_items = [d.get("text") for d in (prev.get("items") or []) if d.get("text")]
            fact_texts = [f["text"] for f in facts]
            prompt = DESIRE_EXTRACT_PROMPT.format(
                facts=json.dumps(fact_texts, ensure_ascii=False),
                prev_desires=json.dumps(prev_items, ensure_ascii=False),
                user_message=(user_message or "")[:1000],
                ai_response=(ai_response or "")[:1000],
            )
            raw = self.llm_client.complete(
                system_prompt=prompt,
                user_content="갱신된 목표 목록을 JSON 으로만 출력하세요.",
                model=getattr(self.llm_client, "aux_model", None),
                max_tokens=160,
                temperature=0.2,
            )
            items = self._parse_desire_items(raw)
            if items is None:
                return None   # 파싱 실패 → 기존 유지(intention 단계는 기존 desire 로 진행)
            return self._persist_desires(conversation_id, items)
        except Exception as e:
            self.logger.debug("desire 추출 실패(무시): %s", e)
            return None

    def _extract_and_persist_intention(self, conversation_id: str, facts: list,
                                       desire_items: Optional[list],
                                       user_message: str, ai_response: str):
        """Belief(사실)·Desire(목표) 위에서 Intention(AI 가 다음에 할 행동)을 정해 영속.
        desire_items 가 None 이면(이번 턴 desire 추출 실패) 기존 desire 를 읽어 쓴다.
        실패해도 조용히 넘어간다(부가 정보)."""
        try:
            if desire_items is None:
                desire_items = (self.state_tracker.get_desires(conversation_id) or {}).get("items") or []
            desire_texts = [d.get("text") for d in desire_items if d.get("text")]
            fact_texts = [f["text"] for f in facts]
            prompt = INTENTION_EXTRACT_PROMPT.format(
                facts=json.dumps(fact_texts, ensure_ascii=False),
                desires=json.dumps(desire_texts, ensure_ascii=False),
                user_message=(user_message or "")[:1000],
                ai_response=(ai_response or "")[:1000],
            )
            raw = self.llm_client.complete(
                system_prompt=prompt,
                user_content="다음에 할 행동을 JSON 으로만 출력하세요.",
                model=getattr(self.llm_client, "aux_model", None),
                max_tokens=180,
                temperature=0.2,
            )
            parsed = self._parse_intention(raw)
            if parsed is None:
                return   # 파싱 실패 → 기존 유지
            self._persist_intention(conversation_id, parsed)
            # ORC-603 — 여기서 능동발화를 요청하지 **않는다.** 예전에는 사후 추출이
            # proactive 를 낼 때마다, 즉 **매 턴** 요청했다. 그러면 같은 일을 두고
            # 턴마다 말을 걸겠다고 신청하는 꼴이라 게이트가 없으면 스팸이 되고,
            # 게이트가 있으면 대부분 버려져 dedupe 키만 오염된다.
            # 요청은 **상태가 실제로 바뀔 때** 한 번만 낸다(_on_intention_transition).
        except Exception as e:
            self.logger.debug("intention 추출 실패(무시): %s", e)

    # 선제 발화를 낼 전이 (ORC-603). **매 턴이 아니라 여기서만** 낸다.
    _SPEAK_ON = ("completed", "failed")

    def _on_intention_transition(self, intention, from_status: str, trigger: str) -> None:
        """의도 상태가 바뀐 **직후** 불린다 (ORC-603).

        도구·규칙·sweeper 세 경로가 전부 `store.transition()` 을 지나므로 여기 하나만
        걸면 된다. 그리고 **절대 블로킹하면 안 된다** — `finish_intention` 은
        chat_stream 툴 루프 안에서 실행되고, 그 루프는 사용자가 첫 글자를 기다리는
        경로다(ORC-209). 문장 생성은 LLM 호출이므로 데몬 스레드로 던진다.
        """
        try:
            if intention is None:
                return
            # ORC-512 (b) — 의도가 닫히면 그 run 도 멈춘다. 도구·규칙·sweeper 어느
            # 경로로 닫혔든 여기 하나로 덮인다. 안 돌고 있으면 그냥 False 다(멱등).
            if intention.status in ("dropped", "failed", "completed"):
                runner = getattr(self, "intention_runner", None)
                if runner:
                    runner.cancel(intention.id, "intention_" + intention.status)
            if intention.status not in self._SPEAK_ON:
                return
            if not (intention.proactive and self.utterance_engine):
                return
            threading.Thread(
                target=self._request_proactive_from_intention,
                args=(intention.conversation_id, intention),
                name="proactive-intention", daemon=True).start()
        except Exception as e:
            self.logger.debug("전이 후 선제발화 요청 실패(무시): %s", e)

    def _intention_outcome(self, intention, done: bool) -> str:
        """선제 발화가 근거로 쓸 **결과 본문**. `status_reason` 이 아니라 여기서 온다.

        `status_reason` 은 이제 80자 기계 사유다(store.STATUS_REASON_MAX). 그것만 보고
        문장을 만들면 모델은 근거 없이 `goal` 만으로 말하게 되고, 그게 바로 45f22f8 이
        고친 *"논문들 찾았어요"* 거짓말이다. 그래서 재료를 옮긴다.

        **상태별로 다른 곳을 본다.** 성공했을 때만 결과물을 보고, 실패했을 때는
        절대 보지 않는다 — 실패한 의도에 직전 라운드의 성공 산문이나 진행 중 낙관 메모가
        '결과' 로 붙으면, "끝내지 못했다" 프롬프트와 정면으로 모순되는 문장이 나간다.

          completed : artifact(결과물의 정본) → 전이 이벤트 detail → status_reason
          그 외     : obstacle(막힌 지점) → status_reason(=Agent 의 error)
                      결과물(artifact/finding)은 **읽지 않는다**
        """
        store = getattr(self, "intention_store", None)
        fallback = (getattr(intention, "status_reason", "") or "").strip()
        if not store:
            return fallback
        iid = getattr(intention, "id", "")
        try:
            kinds = ("artifact",) if done else ("obstacle",)
            rows = store.memory(iid, limit=3, kinds=kinds)
            for r in reversed(rows):
                t = (r.get("text") or "").strip()
                if t:
                    return t
            if done:
                # artifact 가 없는 경로(예: sweeper 판정)를 위해 전이 이벤트의 원문.
                # events() 는 **이미 최신순(DESC)** 이다 — 뒤집으면 생성 이벤트를 집는다.
                for e in store.events(iid, limit=5):
                    if e.get("to_status") == getattr(intention, "status", ""):
                        d = (e.get("detail") or "").strip()
                        if d:
                            return d
        except Exception as e:
            self.logger.debug("결과 본문 조회 실패(무시): %s", e)
        return fallback

    def _request_proactive_from_intention(self, conversation_id: str, intention):
        """작업이 끝났음을 **결과와 함께** 알린다.

        ⚠ 예전에는 문장을 `goal` 에서 만들었다. 그래서 Agent 가 *"저는 그건 못 합니다"*
        라고 거절해도 **"논문들 찾았어요"** 라고 말했다 — 시스템이 사용자에게 거짓말을
        했고, 그 뒤로 아무리 기다려도 결과가 안 왔다(실측). 목표는 *하려던 것*이지
        *한 것*이 아니다. 이제 **결과 요약(status_reason)** 을 재료로 쓴다.

        그리고 결과가 길면 문장 하나로 뭉개지 않고 **본문을 그대로 화면에 붙인다** —
        사용자가 원한 것은 "찾았다는 소식" 이 아니라 찾은 것 자체다.

        엔진 게이트(침묵 3분·쿨다운·중복키·모드)를 그대로 통과해야 실제 발화된다(§14.3).
        """
        if not self.utterance_engine:
            return
        goal = (getattr(intention, "goal", "") or "").strip()
        done = intention.status == "completed"
        outcome = self._intention_outcome(intention, done)
        if not (goal or outcome):
            return
        # 결과 본문 — 발화는 짧게 가되, 실물은 화면에 남긴다(ORC-515 는 '발화' 경로를
        # 규정하지, 결과를 감추라는 뜻이 아니다).
        if done and len(outcome) > 80 and self.gui:
            try:
                self.gui.add_mivis_message(
                    "[작업 완료] %s\n\n%s" % (goal, outcome), conversation_id)
            except Exception:
                pass
        try:
            # 건조한 목표 서술을 캐릭터가 먼저 건넬 자연스러운 한 문장으로 변환.
            phrase = self.llm_client.complete(
                system_prompt=(
                    "너는 AI 조수가 사용자에게 '먼저 말을 거는' 한 문장을 만든다.\n"
                    + ("아래 작업을 **끝냈다**고 알리는" if done
                       else "아래 작업을 **끝내지 못했다**고 알리는") + " 짧고 부담 없는\n"
                    "한 문장(한국어)으로 바꿔라. 한 문장만, 따옴표·설명 없이 출력.\n"
                    "**결과에 근거해서만 말해라.** 못 했거나 담당이 아니었으면 못 했다고 "
                    "말하고, 했다고 지어내지 마라.\n"
                    "예: 작업='논문 세 편 비교' → '"
                    + self._user_call() + ", 아까 말씀하신 논문 비교 정리해 뒀어요.'"),
                user_content="작업: %s\n결과: %s" % (goal, outcome[:400] or "(결과 없음)"),
                max_tokens=80,
                temperature=0.7,
            )
            phrase = (phrase or "").strip().strip('"').strip()
            if not phrase:
                return
            from ..conversation.utterance_decision_engine import UtteranceRequest
            ttl = int(((self.config.get("proactive", {}) or {}).get("followup", {}) or {})
                      .get("ttl_minutes", 5)) * 60
            req = UtteranceRequest(
                trigger_type="intention",
                priority="normal",
                # ORC-602 — 키를 **전이 기준**으로. 예전 키는 `intention:{cid}:{turn}` 이라
                # 턴 기반이었고, DENY 도 키를 processed_keys 에 등록하므로
                # **화이트리스트를 고쳐도 이미 오염된 키는 영영 못 나갔다.**
                # 전이 기준이면 새 전이는 언제나 새 키라 오염이 자기 자신에 갇힌다.
                dedupe_key="intention:%s:%s:%s" % (
                    intention.id, intention.status, intention.closed_at or intention.updated_at),
                ttl_seconds=ttl,
                context={"message": phrase, "conversation_id": conversation_id},
            )
            self.utterance_engine.request_utterance(req)
            self.logger.info("Intention 능동발화 요청[%s] %s(%s): %s",
                             conversation_id, intention.id, intention.status, phrase[:40])
        except Exception as e:
            self.logger.debug("intention 능동발화 요청 실패(무시): %s", e)

    @staticmethod
    def _parse_intention(raw: Optional[str]):
        """LLM 출력 {"action","reason","proactive"} 를 파싱. action 비면 None(=기존 유지)."""
        if not raw:
            return None
        text = raw.strip()
        s, e = text.find("{"), text.rfind("}")
        if s != -1 and e != -1 and e > s:
            text = text[s:e + 1]
        try:
            data = json.loads(text)
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        action = str(data.get("action") or "").strip()
        if not action:
            return None
        return {
            "action": action,
            "reason": str(data.get("reason") or "").strip(),
            "proactive": bool(data.get("proactive", False)),
        }

    @staticmethod
    def _parse_desire_items(raw: Optional[str]):
        """LLM 출력 {"desires":[...]} 를 [{text}] 로 파싱. 실패 시 None(=기존 유지)."""
        if not raw:
            return None
        text = raw.strip()
        s, e = text.find("{"), text.rfind("}")
        if s != -1 and e != -1 and e > s:
            text = text[s:e + 1]
        try:
            data = json.loads(text)
        except Exception:
            return None
        items = data.get("desires") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        return [{"text": str(d).strip()} for d in items if str(d).strip()]

    @classmethod
    def _parse_belief_facts(cls, raw: Optional[str]):
        """LLM 출력에서 {"facts":[...]} 를 파싱해 [{text,category,source=ai}] 로 반환.
        항목은 {text,category}(신규) 또는 문자열(구버전 폴백) 둘 다 허용. 실패 시 None(=기존 유지)."""
        if not raw:
            return None
        text = raw.strip()
        # 코드펜스/잡텍스트 방어 — 첫 { 부터 마지막 } 까지만 파싱 시도.
        s, e = text.find("{"), text.rfind("}")
        if s != -1 and e != -1 and e > s:
            text = text[s:e + 1]
        try:
            data = json.loads(text)
        except Exception:
            return None
        facts = data.get("facts") if isinstance(data, dict) else None
        if not isinstance(facts, list):
            return None
        # _norm_belief_fact 로 문자열/dict 둘 다 정규화(카테고리 화이트리스트·빈 항목 제거).
        # 자동추출 결과이므로 source 는 무조건 ai 로 강제.
        out = []
        for f in facts:
            n = cls._norm_belief_fact(f)
            if n:
                n["source"] = "ai"
                out.append(n)
        return out

    def _push_bdi_update(self, conversation_id: str = None):
        """BDI 상태 변경을 렌더러로 푸시(BDI 탭 라이브 갱신). 활성 세션 변경만 푸시한다
        (백그라운드 세션 belief 가 바뀌어도 보고 있는 탭과 다르면 굳이 안 보냄)."""
        cid = conversation_id or self._active_cid
        if not cid:
            return
        # 활성 탭이 보는 세션이 아니면 푸시 생략(다른 세션 BDI 를 덮어쓰지 않게).
        if conversation_id and self._active_cid and conversation_id != self._active_cid:
            return
        if self.gui is not None and hasattr(self.gui, "bdi_update"):
            try:
                self.gui.bdi_update(self.get_bdi_state(cid))
            except Exception:
                pass

    def get_bdi_state(self, conversation_id: str = None) -> Dict[str, Any]:
        """해당(없으면 활성) 세션의 BDI 상태(Belief/Desire/Intention + 실효 프롬프트)."""
        cid = conversation_id or self._active_cid
        beliefs = (self.state_tracker.get_beliefs(cid) if (self.state_tracker and cid) else {})
        beliefs = dict(beliefs or {})
        # 프론트(카드 UI)가 레거시 문자열·신규 dict 를 일관되게 받도록 facts 를 정규화해 전달.
        beliefs["facts"] = self._norm_belief_facts(beliefs.get("facts"))
        # Desire(사용자 목표) — BDI 의 D. 탭이 표시하고, 응답 프롬프트에도 주입된다.
        desires = (self.state_tracker.get_desires(cid) if (self.state_tracker and cid) else {}) or {}
        # Intention(AI 가 다음에 할 행동) — BDI 의 I.
        intention = (self.state_tracker.get_intention(cid) if (self.state_tracker and cid) else {}) or {}
        mode = ""
        try:
            if getattr(self, "user_mode_manager", None):
                mode = str(self.user_mode_manager.get_current_mode())
        except Exception:
            pass
        # 실효 system 프롬프트 = 캐릭터 본문(+emotion 등) + 사용자 정보 + 이 세션의
        # belief + desire + intention 블록. 사용자 정보를 빼면 "설정에 썼는데 여기엔
        # 안 보인다" 는 오진을 부른다 — 실제로는 실려 나가고 있는데도.
        effective = ""
        try:
            if cid and self.llm_client and hasattr(self.llm_client, "_effective_system_prompt"):
                effective = self.llm_client._effective_system_prompt(
                    self._format_user_profile_block()
                    + self._format_belief_block(cid) + self._format_desire_block(cid)
                    + self._format_intention_block(cid)
                    + self._format_call_name_rule())
        except Exception:
            pass
        last_decision = (self._sessions.get(cid, {}) if cid else {}).get("last_bdi_decision")
        # §15.3 — 선제발화 발생률 / DENY 사유 분포. 감추지 않는다(ORC-704):
        # intention 발화는 기본 모드에서 100% 거부되고 있었는데 그 사실이 어디에도
        # 보이지 않아 아무도 몰랐다.
        proactive_stats = {}
        try:
            if getattr(self, "utterance_engine", None):
                proactive_stats = self.utterance_engine.decision_stats()
        except Exception:
            pass
        # §15.3 지표 전부 — 완료 판정 주체 분포, 미해소 capability, 재계획 쓰래싱,
        # 유령 의도 수, sweeper 마지막 동작(데몬 동결 감지).
        bdi_metrics = {}
        try:
            if getattr(self, "intention_store", None):
                bdi_metrics = self.intention_store.metrics()
            sw = getattr(self, "sweeper", None)
            if sw:
                bdi_metrics["last_sweep_at"] = sw.last_sweep_at(cid)
                bdi_metrics["sweeper_calls"] = sw.calls
                bdi_metrics["sweeper_sweeps"] = sw.sweeps
        except Exception:
            pass
        # 표(intentions)의 실제 의도 목록. **KV 의 intention 과 다른 것을 가리킬 수 있다.**
        # 실측으로 드러난 문제: 탭은 `intention.action`(사후 추출이 매 턴 덮어쓰는 산문
        # 한 줄)만 보여 주는데, 프롬프트에 실제로 실리는 것은 표의 active 의도다. 그래서
        # 화면에는 "프로젝트의 다른 문서나 코드 파일을 확인해보도록 안내한다" 가 떠 있고,
        # 진짜 추적 중이던 "논문 3개 찾기"(I-0007, suspended)는 **어디에도 안 보였다.**
        # KV 는 옛 빌드 호환으로 그대로 두고(§D7), 표의 목록을 나란히 내보낸다.
        intentions = []
        try:
            store = getattr(self, "intention_store", None)
            if store and cid:
                for it in store.open_intentions(cid, limit=12):
                    intentions.append({
                        "id": it.id, "goal": it.goal, "status": it.status,
                        "source": it.source, "capability": it.capability or "",
                        "done_when": it.done_when or "",
                        "status_reason": (it.status_reason or "")[:200],
                        "miss_streak": it.miss_streak, "replan_count": it.replan_count,
                        "updated_at": it.updated_at, "last_advanced_at": it.last_advanced_at,
                        # 무엇을 하고 있었는지 — breadcrumb 이 곧 '작업 기록'이다.
                        "memory": [{"kind": m.get("kind"), "text": (m.get("text") or "")[:120],
                                    "tool": m.get("source_tool") or ""}
                                   for m in store.memory(it.id, limit=5)],
                    })
        except Exception as e:
            self.logger.debug("의도 목록 조회 실패(무시): %s", e)
        return {
            "conversation_id": cid,   # 어느 세션의 BDI 인지(라이브 푸시 시 탭이 맞는지 검사용)
            "beliefs": beliefs or {},
            "desires": desires,       # {items:[{text}], updated_at, turn}
            "intention": intention,   # {action, reason, proactive, ...} — 옛 UI 호환(KV)
            "intentions": intentions,  # 표의 실제 의도들(active+suspended). 신 UI 가 읽는다.
            "mode": mode,
            "last_decision": last_decision,
            "effective_prompt": effective,
            "proactive_stats": proactive_stats,   # {counts, allowed, denied, deferred, recent}
            "bdi_metrics": bdi_metrics,           # §15.3
        }

    def bdi_save_beliefs(self, conversation_id: str = None, facts=None) -> Dict[str, Any]:
        """메모리(belief) 카드를 사람이 편집/추가/삭제한 결과를 통째로 저장한다(BDI 탭).
        facts = [{text, category, source}] 전체 목록. 프론트가 편집한 최종본을 그대로 받아
        저장하므로 추가/수정/삭제가 한 경로로 처리된다(settings_save 와 같은 패턴).
        사람이 UI 에서 편집한 항목은 source='manual' 로 기록해 자동추출이 덮어쓰지 않게 한다."""
        cid = conversation_id or self._active_cid
        if not cid or not self.state_tracker:
            return {"ok": False, "error": "활성 대화가 없습니다."}
        try:
            # UI 에서 온 항목은 manual 로 강제(사람이 만진 건 보존 대상). 정규화로 빈 항목 제거.
            norm = []
            for it in self._norm_belief_facts(facts):
                it["source"] = "manual"
                norm.append(it)
            prev = self.state_tracker.get_beliefs(cid) or {}
            beliefs = {
                "facts": norm,
                "updated_at": datetime.now().isoformat(),
                "turn": int(prev.get("turn") or 0),
            }
            self.state_tracker.set_beliefs(cid, beliefs)
            self._push_bdi_update(cid)
            self.logger.info("BDI 메모리 저장[%s]: %d개", cid, len(norm))
            return {"ok": True, "beliefs": beliefs}
        except Exception as e:
            self.logger.error("bdi_save_beliefs 오류: %s", e)
            return {"ok": False, "error": str(e)}

    # BDI 작업(사람 없이 도는 조사)에 그룹을 정하지 않은 에이전트가 받는 범위 — 읽기 위주.
    # None(전 그룹)을 주면 화면 리모컨·재생·의도 조작·웹 클릭까지 열린다(감사 실측). 부작용 도구는
    # 여기 들어 있어도 llm_client 의 side_effect 검사가 백그라운드에서 막는다(두 겹).
    _BDI_BACKGROUND_GROUPS = ["core", "web", "files", "calendar", "daily", "health", "transport"]

    def _init_intention_store(self):
        """Intention 저장소를 열고 스키마를 올린다 (설계서 §16, Phase 1).

        **여기서 나는 어떤 예외도 앱을 세우지 못한다.** Phase 1 의 저장소는 아직
        읽는 곳이 없는 순수 추가분이고, 실패하면 `intention:` KV 를 tracker 가
        예전처럼 직접 쓰는 옛 경로로 자동으로 되돌아간다(ORC-903 폴백).
        """
        self.intention_store = None
        try:
            from ..bdi.store import IntentionStore
            store = IntentionStore(self.state_db_path())
            store.migrate()
            # ORC-603 — 발화 요청은 상태 전이 시점에만. 도구·규칙·sweeper 세 경로가
            # 전부 store.transition() 을 지나므로 여기 한 곳에 건다.
            store.on_transition = self._on_intention_transition
            self.state_tracker.attach_intention_store(store)
            self.intention_store = store
            self.logger.info("Intention 저장소: %s", store.stats())
            self._init_agent_layer()
            self._reset_orphan_runs()
            self._init_sweeper()
            # 기동 순서상 LLM 이 먼저 초기화되므로 그때는 저장소가 없었다. 지금 등록한다.
            self._register_intention_tools()
        except Exception as e:
            self.logger.warning("Intention 저장소 초기화 실패(옛 KV 경로로 계속): %s",
                                e, exc_info=True)

    def _init_agent_layer(self):
        """Agent Registry + Runner (설계서 §12·§13).

        ORC-503 — Agent 등록은 `MivisApp` **외부**에서 이뤄져야 한다. 그래서 여기서는
        레지스트리를 만들고 폴백만 꽂는다. 전문 Agent 는 `bdi/agents/` 가 스스로
        등록한다(Phase 6b~).
        """
        self.agent_registry = None
        self.intention_runner = None
        try:
            from ..bdi.agent import ConversationalAgent
            from ..bdi.registry import AgentRegistry
            from ..bdi.runner import IntentionRunner

            reg = AgentRegistry()
            reg.set_fallback(ConversationalAgent())     # ORC-505
            cfg = (self.config.get("proactive", {}) or {}).get("bdi", {}) or {}
            # ORC-503 — 전문 Agent 등록은 앱이 아니라 bdi/agents.py 가 한다.
            # 캘린더 서비스가 없으면 그 Agent 를 켜 봐야 도구가 실패만 한다.
            enabled = cfg.get("agents")
            if enabled is None and not getattr(self, "calendar_service", None):
                enabled = []
            from ..bdi.agents import register_builtin_agents
            register_builtin_agents(reg, enabled=enabled)
            runner = IntentionRunner(
                max_concurrent_runs=int(cfg.get("max_concurrent_runs", 1)),
                on_result=self._on_run_result,
                emit=self._emit_run_event)
            self.agent_registry, self.intention_runner = reg, runner
            self.logger.info("Agent 계층: agent %d개, capability %s, 동시실행 %d",
                             len(reg), reg.capabilities() or "없음",
                             runner.max_concurrent_runs)
        except Exception as e:
            self.logger.warning("Agent 계층 초기화 실패(백그라운드 실행 없이 계속): %s",
                                e, exc_info=True)

    def _init_sweeper(self):
        """Sweeper (설계서 §8.3) + 오래된 `dropped` 정리.

        정리는 **기동 시 한 번**만 한다 — 90일 지난 행이 매 턴 생기지는 않으므로
        턴 경로에 둘 이유가 없다.
        """
        self.sweeper = None
        try:
            from ..bdi.sweeper import Sweeper
            cfg = (self.config.get("proactive", {}) or {}).get("bdi", {}) or {}
            if not cfg.get("sweeper_enabled", True):
                self.logger.info("Sweeper 비활성(설정)")
                return
            self.sweeper = Sweeper(
                self.intention_store, lambda: self.llm_client,     # 설정 저장으로 바뀐 새 클라이언트를 따라간다
                min_idle_hours=float(cfg.get("sweep_idle_hours", 6)),
                min_interval_minutes=float(cfg.get("min_sweep_interval_minutes", 10)),
                max_batch=int(cfg.get("sweep_max_batch", 8)))
            # 3단 정리 — 순서가 중요하다. 닫아야(1·2) 지울 것이 생긴다(3).
            #   ① legacy 백필 잔해: 나이 무관, 한 번에. 재개도 진전도 구조적으로 불가능.
            #   ② 오래 방치된 tool suspended: 설계서 §6.3 의 `drop_after` — 전이표에만
            #      있고 구현이 없어서, 그동안 suspended 를 닫는 주체가 아무도 없었다.
            #   ③ 그렇게 dropped 가 된 것들을 90일 뒤 실제로 삭제(기존 동작).
            n1 = self.intention_store.close_legacy()
            n2 = self.intention_store.expire_stale_suspended(
                int(cfg.get("suspended_expire_days", 30)))
            n3 = self.intention_store.purge_old_dropped(
                int(cfg.get("dropped_retention_days", 90)))
            if n1 or n2 or n3:
                self.logger.info("의도 정리: legacy %d건 닫음 · 방치 %d건 닫음 · 오래된 것 %d건 삭제",
                                 n1, n2, n3)
        except Exception as e:
            self.logger.warning("Sweeper 초기화 실패(없이 계속): %s", e, exc_info=True)

    def _reset_orphan_runs(self):
        """§13.7 — 재시작을 넘는 in-flight run 은 **만들지 않는다.**

        기동 시 `active` 인데 도는 run 이 없으면 그것은 지난 실행이 남긴 유령이다.
        저널도 크래시 복구도 두지 않는 대신, 눈에 보이게 `suspended(app_restart)` 로
        내려놓는다 — 사용자가 재개를 원하면 §9.4 경로가 그대로 되살린다.

        **capability 없는 의도는 건드리지 않는다.** 그것들은 백그라운드 run 이 아니라
        대화로 이어가는 것이라 재시작과 무관하다.
        """
        store = getattr(self, "intention_store", None)
        if not store:
            return
        try:
            # ⚠ 예전에는 `capability` 있는 것만 정리했다. 틀렸다 — `start_intention` 은
            #   capability 유무와 무관하게 **항상** run 을 띄운다(없으면 폴백 Agent).
            #   그래서 capability 없는 active 의도도 재시작 뒤엔 도는 run 이 없는 유령이다.
            #   실측: 그런 의도 하나가 9시간을 살아남아 매 턴 프롬프트에 실렸다.
            n = 0
            for it in store.all_active():
                if store.transition(it.id, "suspended", "app_restart", "system"):
                    n += 1
            if n:
                self.logger.info("재시작 고아 의도 %d건을 suspended(app_restart) 로 정리", n)
        except Exception as e:
            self.logger.debug("고아 run 정리 실패(무시): %s", e)

    def _emit_run_event(self, kind: str, payload: dict) -> None:
        """Runner/Agent → 상태바 푸시. Py→JS 단방향이라 allowlist 가 필요 없다(ORC-513)."""
        if not self.gui:
            return
        try:
            if kind == "run" and hasattr(self.gui, "bdi_run"):
                self.gui.bdi_run(payload.get("phase", "start"), payload.get("run_id", ""),
                                 payload.get("intention_id", ""), payload.get("goal", ""),
                                 payload.get("summary", ""), payload.get("elapsed_ms", 0))
            elif kind == "act" and hasattr(self.gui, "bdi_act"):
                self.gui.bdi_act(payload.get("name", ""), payload.get("state", "go"),
                                 payload.get("elapsed_ms", 0), run_id=payload.get("run_id"))
            elif kind == "replan" and hasattr(self.gui, "bdi_replan"):
                self.gui.bdi_replan(payload.get("reason", ""), payload.get("run_id"))
        except Exception:
            pass

    def _on_run_result(self, handle, result) -> None:
        """run 이 끝났다 — 상태를 전이시킨다. **여기서 발화하지 않는다**(ORC-515).

        발화는 전이가 `_on_intention_transition` 을 깨우고, 그것이 발화 게이트를
        지나며 일어난다. 그 경로 하나만 두어야 침묵·쿨다운·모드가 우회되지 않는다.
        """
        # run 스레드에서 불린다 — 이 run 이 쥔 AI 브라우저를 놓는다.
        try:
            from ..llm.agent_tools import release_browser
            release_browser()
        except Exception:
            pass
        store = getattr(self, "intention_store", None)
        if not store:
            return
        try:
            status = getattr(result, "status", None)
            if handle.status == "cancelled" and handle.reason == "replan":
                # 목표가 바뀌어 멈춘 것 — 보류가 아니라 새 목표로 다시 띄운다(update_intention).
                it = store.get(handle.intention_id) if hasattr(store, "get") else None
                if it is not None and getattr(it, "status", "") == "active":
                    self.start_intention_run(it)
            elif handle.status == "cancelled":
                store.transition(handle.intention_id, "suspended", "user_cancel", "user",
                                 detail=(handle.reason or ""))
            elif status == "completed":
                for f in (getattr(result, "findings", None) or [])[:5]:
                    t = (f or {}).get("text") if isinstance(f, dict) else str(f)
                    if t:
                        store.add_memory(handle.intention_id, handle.conversation_id,
                                         "finding", t, source_tool=handle.run_id)
                # 산문(작업 결과 전문)은 detail 로 보낸다. 표의 status_reason 에 넣으면
                # 캐릭터 대사가 '왜 이 상태가 되었나' 자리를 차지한다(실측 I-0005/6).
                # 결과물은 이미 intention_memory 의 artifact 로도 남아 있다.
                store.transition(handle.intention_id, "completed", "agent_done", "agent",
                                 detail=(getattr(result, "summary", "") or "")[:500])
            elif status == "needs_user":
                # §13.6 — 판단이 필요하면 실패가 아니라 보류다. 대화로 되묻는다.
                # 승인 대기(ORC-508)도 같은 경로를 쓴다 — 별도 상태를 만들지 않는다.
                summary = (getattr(result, "summary", "") or "")
                approval = "확인이 필요" in summary
                store.transition(
                    handle.intention_id, "suspended",
                    "awaiting_approval" if approval else "needs_user",
                    "agent", detail=summary[:500])
                # 제안 내용은 이미 obstacle 로 기억에 남아 있다(ORC-508). 사용자에게
                # 묻는 것은 **발화 엔진을 통해서만** 한다(ORC-515) — runner 도 여기도
                # 직접 말하지 않는다.
                self._ask_user_about(handle, summary)
            else:
                # ORC-516 — 왜 실패했는지가 행에 남아야 한다.
                # ORC-516 — 왜 실패했는지가 남아야 한다. 짧은 사유는 표에, 전문은 이벤트에.
                _err = (getattr(result, "error", None) or handle.reason or "알 수 없는 실패")
                store.transition(handle.intention_id, "failed", _err, "agent",
                                 detail=_err[:500])
        except Exception as e:
            self.logger.error("run 결과 반영 실패: %s", e, exc_info=True)
        finally:
            self.intention_runner and self.intention_runner.forget(handle.intention_id, handle)
            self._push_bdi_update(handle.conversation_id)
            # 밀려서 못 돌던 의도를 이어서 띄운다.
            self._pickup_pending_run(handle.conversation_id)

    def _pickup_pending_run(self, conversation_id: str) -> None:
        """run 자리가 비면 **기다리던 active 의도**를 집어 올린다.

        ⚠ 이게 없어서 의도 하나가 9시간 동안 `active` 인 채 아무 일도 안 일어났다(실측).
        `max_concurrent_runs=1` 인데 2초 간격으로 두 개가 만들어졌고, 두 번째는
        `runner.start()` 가 None 을 돌려준 채 **아무도 재시도하지 않았다.**
        그 의도는 프롬프트에 계속 실려서(orch_len>0) 모델은 매 턴 "작업 중" 이라고
        믿고 *"준비 중입니다, 기다려 주세요"* 만 반복했다 — 사용자 입장에선 영영 답이 없다.

        거절을 조용히 버리지 않는 것이 요점이다. 자리가 나면 반드시 누군가 잇는다.
        """
        store, runner = (getattr(self, "intention_store", None),
                         getattr(self, "intention_runner", None))
        if not (store and runner and conversation_id):
            return
        try:
            for it in store.active(conversation_id, limit=self.ACTIVE_INJECT_FULL + 2):
                if runner.is_running(it.id):
                    continue
                if self.start_intention_run(it):
                    self.logger.info("대기하던 의도를 이어서 시작: %s", it.id)
                    return
        except Exception as e:
            self.logger.debug("대기 run 픽업 실패(무시): %s", e)

    def _ask_user_about(self, handle, question: str) -> None:
        """`needs_user` 를 사용자에게 묻는다 — **발화 엔진 경유**(ORC-515).

        `trigger_type="followup"` 인 이유: 이것은 AI 가 스스로 꺼내는 제안(intention)이
        아니라 **사용자의 답을 기다리는 질문**이다. followup 은 QUIET 에서도 기존
        규칙대로 다뤄지고, 침묵 조건은 그대로 적용된다(§14.3 — 새 규칙을 만들지 않는다).
        """
        if not (self.utterance_engine and question):
            return
        try:
            from ..conversation.utterance_decision_engine import UtteranceRequest
            self.utterance_engine.request_utterance(UtteranceRequest(
                trigger_type="followup", priority="normal",
                dedupe_key="needs_user:%s:%s" % (handle.intention_id, handle.run_id),
                ttl_seconds=600,
                context={"message": question[:200],
                         "conversation_id": handle.conversation_id}))
        except Exception as e:
            self.logger.debug("needs_user 질문 요청 실패(무시): %s", e)

    def start_intention_run(self, intention) -> bool:
        """capability 있는 의도를 백그라운드로 띄운다. **join 하지 않는다**(ORC-209-a).

        `start_intention` 툴이 이것을 부르고, 그 툴은 사용자가 첫 글자를 기다리는
        `chat_stream` 루프 안에 있다. 여기서 기다리면 **논문을 다 읽을 때까지 아무
        글자도 안 나온다.**
        """
        reg, runner, store = (getattr(self, "agent_registry", None),
                              getattr(self, "intention_runner", None),
                              getattr(self, "intention_store", None))
        if not (reg and runner and store and intention):
            return False
        try:
            agent, unresolved = reg.resolve(intention.capability)   # ORC-506
            if agent is None:
                return False
            if unresolved:
                # ORC-506-b — 폴백이 **조용히 감추면 안 된다.** 원문을 그대로 남긴다:
                # 'reserch'(오타)와 'image_generation'(없는 기능)은 다른 신호다.
                store.update(intention.id, trigger="system",
                             detail="capability_unresolved:%s" % unresolved,
                             reason=intention.reason)
                self._emit_run_event("replan", {"reason": "미지원 능력: %s" % unresolved})

            from ..bdi.agent import AgentContext, RunBudget
            cfg = (self.config.get("proactive", {}) or {}).get("bdi", {}) or {}

            def ctx_factory(handle):
                # 이건 run 스레드 안에서 불린다(runner._body). 이 스레드의 도구는 '사람이 없다'를 알아야 한다 —
                # AI 브라우저는 뒤에서 열고(화면을 빼앗지 않음), 화면 리모컨은 거절하고, 의도 도구는 앞에 떠 있는
                # 탭이 아니라 이 의도의 대화를 본다. 예약 작업(_run_scheduled_task)과 같은 문맥이다.
                self._turn_local.background = True
                self._turn_local.cid = intention.conversation_id
                return AgentContext(
                    intention_id=intention.id,
                    conversation_id=intention.conversation_id,
                    store=store, llm=self.llm_client,
                    emit=lambda k, p: self._emit_run_event(
                        k, dict(p, run_id=handle.run_id)),
                    # ORC-511 — Agent 는 이것을 도구 호출 사이·LLM 라운드 사이에서 본다.
                    should_stop=lambda: handle.cancel.is_set(),
                    budget=RunBudget(
                        max_tool_calls=int(cfg.get("max_tool_calls", 12)),
                        max_seconds=float(cfg.get("max_seconds", 180)),
                        max_llm_rounds=int(cfg.get("max_llm_rounds", 6))),
                    tool_groups=getattr(agent, "tool_groups", None) or list(self._BDI_BACKGROUND_GROUPS))

            return runner.start(intention, agent, ctx_factory) is not None
        except Exception as e:
            self.logger.warning("run 시작 실패(대화로 계속): %s", e, exc_info=True)
            return False

    def cancel_intention_run(self, intention_id: str = "", reason: str = "user") -> dict:
        """UI 중단 버튼 / "그만" 경로. 신호만 보내고 즉시 반환한다.

        reason='replan' 은 중단이 아니라 다시 띄우기다 — 끝나면 _on_run_result 가 새 목표로 다시 시작한다.
        """
        runner = getattr(self, "intention_runner", None)
        if not runner:
            return {"ok": False, "error": "runner 없음"}
        if intention_id:
            return {"ok": runner.cancel(intention_id, reason or "user"), "id": intention_id}
        n = runner.cancel_all("user")
        return {"ok": n > 0, "cancelled": n}

    def _register_intention_tools(self):
        """의도 도구 6개를 LLM 클라이언트에 등록한다 (설계서 §7).

        **두 곳에서 불린다** — `_initialize_llm`(도구 등록 자리)과
        `_init_intention_store`(저장소가 생긴 뒤). 기동 순서상 LLM 이 먼저라 첫
        호출에서는 저장소가 없어 그냥 넘어가고, 설정 저장으로 클라이언트가 새로
        만들어질 때는 첫 호출이 실제로 등록한다. `register_function` 은 같은 이름을
        덮어쓰므로(P0-4) 두 번 불려도 정의는 하나뿐이다.
        """
        if not (self.llm_client and getattr(self, "intention_store", None)):
            return
        try:
            from ..bdi.tools import register_intention_tools
            register_intention_tools(
                self.llm_client, self.intention_store,
                # 그 턴의 대화 — 앞에 떠 있는 탭(_active_cid)이 아니다. A 에서 보낸 긴 턴 도중 B 탭으로 옮기면
                # start_intention 이 B 에 의도를 만들었다(감사 실측). 턴 문맥이 없는 경로만 활성 탭으로.
                get_cid=self._turn_cid,
                on_change=self._push_bdi_update,
                get_turn_tools=lambda: (self._session(self._turn_cid()) or {}).get("turn_tools"),
                capabilities=(self.agent_registry.capabilities()
                              if getattr(self, "agent_registry", None) else None),
                start_run=self.start_intention_run,
                cancel_run=lambda iid, reason="user": self.cancel_intention_run(iid, reason))
        except Exception as e:
            self.logger.warning("의도 도구 등록 실패(BDI 도구 없이 계속): %s", e, exc_info=True)
