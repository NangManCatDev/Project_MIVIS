# -*- coding: utf-8 -*-
"""latency_baseline 채취용 턴 러너 (설계서 ORC-R1-c / ORC-R2).

**앱 GUI 없이 채팅 경로만** 돌린다. 프롬프트 조립·도구 노출·trace 배관은 실제와
같은 코드를 지나므로, 여기서 나온 first_token 지연은 화면에서 재는 것과 같은 값이다.

    python tools/run_baseline_turns.py --dry            # API 안 씀. 배관만 확인
    python tools/run_baseline_turns.py --turns 30       # 실제 API. **과금됨**
    python tools/run_baseline_turns.py --turns 30 --with-intention
    python tools/collect_baseline.py mivis_baseline.log

**--with-intention 이 있는 이유.** ORC-R2 는 *"활성 의도가 있어도 첫 토큰 지연은
불변"* 을 요구한다. 두 번 돌려(없이 / 있이) first_token p95 를 비교하는 것이
그 요구를 **실측으로** 바꾸는 유일한 방법이다.

**비용 주의.** 턴마다 실제 LLM 호출이 일어난다. 사후 BDI 데몬(belief/desire/intention
추출 3콜)은 기본으로 **끈다** — 비동기라 첫 토큰 지연과 무관한데 비용은 4배가 된다.
데몬까지 포함해 재려면 `--with-daemon`.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main.app import MivisApp                                    # noqa: E402
from main.conversation.conversation_state_tracker import ConversationStateTracker  # noqa: E402

# 실사용에 가까운 한국어 질의. 길이·도구 유발 여부를 섞는다 — 프롬프트 크기가
# 한 종류면 p95 가 그 한 종류의 지연일 뿐이다.
MESSAGES = [
    "안녕, 오늘 기분 어때?", "지금 몇 시야?", "오늘 날씨 어때?",
    "파이썬에서 리스트랑 튜플 차이가 뭐야?", "간단한 저녁 메뉴 추천해줘",
    "요즘 뭐 하고 지냈어?", "커피랑 차 중에 뭐가 나아?",
    "재귀 함수를 세 줄로 설명해줘", "이번 주에 뭐 할지 같이 정리해보자",
    "고마워, 도움이 됐어", "SQLite 랑 PostgreSQL 은 언제 갈라져?",
    "짧게 농담 하나 해줘", "집중이 안 될 때 어떻게 해?",
    "한국어 존댓말이랑 반말 차이를 설명해줘", "책 한 권 추천해줘",
]


class FakeLLM:
    """--dry 용. 실제 클라이언트와 같은 시그니처로 스트리밍을 흉내낸다."""

    def __init__(self):
        self.function_definitions, self.function_meta, self.functions = [], {}, {}
        self.api_calls = 0
        self.few_shot = []
        self.system_prompt = "테스트"

    def _defs_for(self, a=None, b=None): return None
    def _allowed_names(self, a=None, b=None): return None
    def requires_approval(self, n): return False
    def _effective_system_prompt(self, s=None): return "테스트" + (s or "")

    def register_function(self, name, description, parameters, func, **kw):
        self.functions[name] = func
        self.function_meta[name] = {"group": kw.get("group", "core"),
                                    "requires_approval": kw.get("requires_approval", False)}

    def chat_stream(self, message, on_chunk=None, **kw):
        self.api_calls += 1
        time.sleep(0.25)                       # 첫 토큰까지의 왕복을 흉내
        for part in ("네, ", "알겠습니다. ", "답변입니다."):
            if on_chunk:
                on_chunk(part)
            time.sleep(0.02)
        return "네, 알겠습니다. 답변입니다."

    def complete(self, **kw):
        self.api_calls += 1
        return "{}"


class Harness(MivisApp):
    """`_llm_chat_thread` 를 돌리는 데 필요한 것만 갖춘 껍데기. GUI 없음."""

    def __init__(self, db, llm, logger, with_daemon=False):
        self._db = db
        self.logger = logger
        self._active_cid = None
        self._sessions = {}
        self.config = {}
        self.gui = None
        self.usage = None
        self.llm_client = llm
        self.state_tracker = ConversationStateTracker(db)
        self.intention_store = None
        self.agent_registry = None
        self.intention_runner = None
        self.sweeper = None
        self.utterance_engine = None
        self.followup_analyzer = None
        self.voice_synthesis = None
        self.tts_enabled = False
        self._tts_gen = 0
        self._tts_gen_lock = threading.Lock()
        self._turn_route_ids = []
        self._current_user_message = ""
        self._second_events = []          # 세컨드 스크린 기기 이벤트(여기선 항상 빈 값)
        self._second_events_max = 8
        self._with_daemon = with_daemon
        self._init_intention_store()

    def state_db_path(self): return self._db

    # 화면·음성·시각화는 이 측정과 무관하다 — 조용히 삼킨다.
    def _push_visualize(self, *a, **k): pass
    def _speak_response(self, *a, **k): pass

    def _extract_beliefs_async(self, *a, **k):
        # 사후 데몬은 비동기라 first_token 과 무관하지만 턴당 3콜을 쓴다.
        if self._with_daemon:
            return MivisApp._extract_beliefs_async(self, *a, **k)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--turns", type=int, default=30)
    ap.add_argument("--dry", action="store_true", help="API 호출 없이 배관만 확인")
    ap.add_argument("--with-intention", action="store_true",
                    help="활성 의도를 하나 만들고 돌린다 (ORC-R2 비교용)")
    ap.add_argument("--with-daemon", action="store_true",
                    help="사후 BDI 데몬까지 포함 (턴당 3콜 추가)")
    ap.add_argument("--log", default="mivis_baseline.log")
    # TPM 한도(gpt-4o 기본 30k)에 걸리면 그 턴은 first_token 이 없어 표본에서 빠진다.
    # 1회차 30턴에서 실제로 2턴을 그렇게 잃었다 — 표본을 지키려면 간격이 필요하다.
    ap.add_argument("--pace", type=float, default=2.0, help="턴 사이 대기 초")
    ap.add_argument("--db", default=None, help="상태 DB (기본: 임시 DB — 실사용 기록을 안 건드린다)")
    a = ap.parse_args(argv)

    lg = logging.getLogger("baseline")
    lg.setLevel(logging.INFO)
    lg.handlers[:] = []
    h = logging.FileHandler(a.log, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
    lg.addHandler(h)
    lg.addHandler(logging.StreamHandler(sys.stdout))

    # 기본은 **임시 DB**. 측정용 대화가 실사용 기록에 섞이면 나중에 그것이
    # HI/LO 표본으로도 들어가 두 측정이 서로를 오염시킨다.
    db = a.db
    if not db:
        import tempfile
        db = os.path.join(tempfile.mkdtemp(prefix="mivis_bl_"), "state.db")
    print("DB : %s\n로그: %s" % (db, os.path.abspath(a.log)))

    if a.dry:
        llm = FakeLLM()
        print("모드: --dry (API 호출 없음)")
    else:
        from main.llm.llm_client import create_llm_client
        import json
        cfg = json.load(open("config.json", encoding="utf-8")).get("llm", {}) or {}
        # create_llm_client 는 dict 가 아니라 (provider, api_key, model) 을 받는다.
        llm = create_llm_client(cfg.get("provider", "openai"),
                                cfg.get("api_key"), cfg.get("model"))
        if not llm or not llm.initialize():
            print("*** LLM 초기화 실패 — config.json 의 api_key 를 확인하세요.")
            return 2
        print("모드: 실제 API (%s / %s) — **과금됩니다**" % (cfg.get("provider"), cfg.get("model")))

    app = Harness(db, llm, lg, with_daemon=a.with_daemon)
    cid = app.state_tracker.create_conversation("baseline")
    app._active_cid = cid
    app._session(cid)

    if a.with_intention and app.intention_store:
        app.intention_store.create(cid, "기준선 측정용 활성 작업", max_active=3)
        print("활성 의도 1건 생성 — ORC-R2 비교 조건")

    t_start = time.time()
    for i in range(a.turns):
        msg = MESSAGES[i % len(MESSAGES)]
        try:
            app._llm_chat_thread(msg, cid)
        except Exception as e:
            lg.warning("턴 %d 실패: %s", i, e)
        print("  %d/%d" % (i + 1, a.turns), end="\r")
        if a.pace and not a.dry:
            time.sleep(a.pace)
    print("\n%d턴 완료, %.1f초, API 콜 %s"
          % (a.turns, time.time() - t_start, getattr(llm, "api_calls", "?")))
    print("\n다음: python tools/collect_baseline.py %s" % a.log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
