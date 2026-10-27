# -*- coding: utf-8 -*-
"""HI/LO 홀드아웃을 **실제 대화 로그**에서 새로 만든다 (설계서 ORC-310).

**왜 필요한가.** 지금의 `main/bdi/hilo_holdout.json` 은 두 가지 한계가 있다:

  1. 검증셋이 **한 번 태워졌다.** 첫 실행이 오탐 2로 실패했고, 그 실패가 가리킨
     정규화 결함을 고친 뒤 통과했다 — 즉 검증셋을 본 뒤의 통과다.
  2. 40턴이 **실사용 로그가 아니라 손으로 쓴 합성 문장**이다.

그래서 지금 임계값이 검증하는 것은 "튜닝에 안 쓰인 문장에도 일반화되는가" 이지
"실사용에서 옳은가" 가 아니다. 후자는 **실제 대화로만** 확정된다.

**사용법**

    1) 앱을 쓰면서 지속 작업을 만든다("논문 세 편 비교해줘" 같은 것).
       의도가 실제로 생겨야(active) 이 스크립트가 뽑을 것이 있다.
    2) python tools/build_holdout.py            → holdout_draft.json 생성
    3) 그 파일을 열어 각 줄의 "label" 을 채운다  (아래 라벨 설명 참조)
    4) split 을 tune/holdout 으로 반씩 나눈다 (스크립트가 미리 번갈아 채워 둔다)
    5) main/bdi/hilo_holdout.json 을 그것으로 교체
    6) python tools/tune_hilo.py                → 임계 재확정 + 홀드아웃 판정

**⚠ 4번을 한 뒤에는 holdout 쪽을 보지 마라.** 보고 나서 코드를 고치면 그 홀드아웃도
태워진다 — 지금 파일이 그렇게 된 것이다. 실패하면 실패로 보고하고, 고친 뒤에는
**새 대화 로그로 다시** 만들어야 한다.

**라벨**

    related    이 발화는 그 작업의 진행이다        → miss 로 세면 안 된다(오탐)
    unrelated  완전히 다른 화제다                  → miss 로 세어야 한다
    resume     멈춘 작업으로 돌아오는 발화         → should_resume 이 참이어야 한다
    abort      명시적 중단("그만")                 → DROP
    switch     명시적 전환("그거 말고")            → NEEDS_REPLAN
    (지우기)   판단이 애매하면 그 줄을 지워라 — 애매한 라벨은 없느니만 못하다
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MIN_ROWS = 40


def state_db():
    try:
        from main.core import state_paths
        return str(state_paths.state_db_path())
    except Exception:
        return None


def main(argv):
    db = argv[1] if len(argv) > 1 else state_db()
    if not db or not os.path.isfile(db):
        print("상태 DB 를 못 찾았습니다: %s" % db)
        print("  python tools/build_holdout.py <state.db 경로>")
        return 2
    print("DB: %s" % db)

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        ints = conn.execute(
            "SELECT id, conversation_id, goal, created_at, closed_at, status"
            " FROM intentions WHERE source IN ('tool','manual')"
            " ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        print("intentions 표가 없습니다 — 아직 이 기능을 쓴 적이 없는 DB 입니다.")
        print("앱에서 지속 작업을 몇 개 만든 뒤 다시 돌리세요.")
        return 1

    legacy = False
    if not ints:
        # 표 의도가 아직 없으면 **레거시 KV** 로 폴백한다. 그것도 실제 대화에서 나온
        # 목표이고, 무엇보다 짝지어질 **발화가 진짜**다 — 임계값이 맞춰져야 하는 것은
        # 목표 문장이 아니라 사용자가 실제로 쓰는 말투다.
        #
        # ⚠ 한계: 사후 추출 KV 는 매 턴 덮어써지므로 **대화당 마지막 값 하나**뿐이다.
        #   그 대화의 초반 발화는 다른 얘기일 수 있다 — 그래서 라벨이 필요한 것이고,
        #   'unrelated' 가 섞이는 것은 오류가 아니라 정상이다.
        rows_kv = conn.execute(
            "SELECT key, value FROM session_state WHERE key LIKE 'intention:%'").fetchall()
        ints = []
        for r in rows_kv:
            try:
                goal = (json.loads(r["value"] or "{}") or {}).get("action") or ""
            except Exception:
                goal = ""
            if goal.strip():
                ints.append({"id": "legacy", "conversation_id": r["key"].split(":", 1)[1],
                             "goal": goal.strip(), "created_at": "", "closed_at": None,
                             "status": "legacy"})
        legacy = bool(ints)
        if legacy:
            print("표 의도가 없어 **레거시 KV %d건**으로 폴백합니다." % len(ints))
            print("  (발화는 실제, 목표는 사후 추출값 — 대화당 마지막 하나뿐입니다)")

    if not ints:
        print("의도가 하나도 없습니다.")
        print("앱에서 '논문 세 편 비교해줘' 같은 여러 턴짜리 작업을 몇 개 시켜 보세요 —")
        print("모델이 start_intention 을 부르면 그때부터 표본이 쌓입니다.")
        return 1

    rows = []
    for it in ints:
        # 이 의도가 살아 있던 구간의 사용자 발화들. 그 구간의 발화가 곧
        # "이 목표에 대해 사용자가 실제로 뭐라고 했는가" 다.
        end = it["closed_at"] or "9999-12-31"
        start = it["created_at"] or ""      # 레거시는 구간을 모르므로 대화 전체
        # ⚠ CAST(... AS TEXT) 가 필수다. `timestamp` 는 DATETIME 선언이라 **NUMERIC
        #   친화도**를 갖고, 그러면 비교 상대인 '9999' 같은 문자열이 숫자로 강제
        #   변환된다. SQLite 에서 INTEGER 는 언제나 TEXT 보다 작으므로 조건이
        #   전부 거짓이 되어 **한 줄도 안 나온다** — 그런데 오류는 없어서
        #   "대화가 없나 보다" 로 오해하게 된다. 실제로 그렇게 0줄이 나왔다.
        msgs = conn.execute(
            "SELECT content, timestamp FROM conversation_events"
            " WHERE conversation_id = ? AND event_type = 'user_message'"
            "   AND CAST(timestamp AS TEXT) >= ? AND CAST(timestamp AS TEXT) <= ?"
            " ORDER BY timestamp LIMIT 30",
            (it["conversation_id"], start, end)).fetchall()
        for m in msgs:
            text = (m["content"] or "").strip()
            if len(text) < 2:
                continue
            rows.append({"goal": it["goal"], "message": text[:200],
                         "label": "", "split": "", "_intention": it["id"],
                         "_at": m["timestamp"]})
    conn.close()

    # 중복 제거(같은 목표에 같은 말)
    seen, uniq = set(), []
    for r in rows:
        k = (r["goal"], r["message"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)

    # split 을 **번갈아** 미리 채운다 — 사람이 나누면 자기도 모르게 쉬운 것을
    # 튜닝에, 어려운 것을 검증에 몰아 넣는다(또는 그 반대).
    for i, r in enumerate(uniq):
        r["split"] = "tune" if i % 2 == 0 else "holdout"

    out = {
        "_about": "실사용 로그에서 뽑은 HI/LO 라벨 후보. label 을 채워 완성하세요.",
        "_labels": {
            "related": "이 발화는 그 작업의 진행이다 — miss 로 세면 안 된다(suspend 오탐)",
            "unrelated": "완전히 다른 화제다 — miss 로 세어야 한다",
            "resume": "멈춘 작업으로 돌아오는 발화 — should_resume 이 참이어야 한다",
            "abort": "명시적 중단 — DROP",
            "switch": "명시적 전환 — NEEDS_REPLAN",
        },
        "turns": uniq,
    }
    with io.open("holdout_draft.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print("\n후보 %d줄 → holdout_draft.json" % len(uniq))
    if len(uniq) < MIN_ROWS:
        print("*** %d줄뿐입니다. %d줄 이상 모으는 것을 권합니다 —" % (len(uniq), MIN_ROWS))
        print("    표본이 적으면 임계가 그 몇 문장에 과적합됩니다.")
    print("\n다음 순서:")
    print("  1. holdout_draft.json 을 열어 각 줄의 label 을 채운다 (애매하면 그 줄을 지운다)")
    print("  2. main/bdi/hilo_holdout.json 으로 복사")
    print("  3. python tools/tune_hilo.py")
    print("\n⚠ 3번의 검증셋 결과를 본 뒤에 코드를 고치면 그 홀드아웃도 태워집니다.")
    print("   고쳤다면 **새 대화 로그로 다시** 만드세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
