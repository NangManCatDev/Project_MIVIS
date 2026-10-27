"""main/app_parts/sessions.py: 멀티세션 — 세션 런타임·대화 CRUD(브리지 콜백)·직전 대화 복원.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
from datetime import datetime
from typing import Any, Dict


class SessionsMixin:
    """멀티세션 — 세션 런타임·대화 CRUD(브리지 콜백)·직전 대화 복원."""

    def _session(self, cid: str) -> Dict[str, Any]:
        """세션 런타임 상태(없으면 생성). history/trace/decision 을 cid 로 격리."""
        s = self._sessions.get(cid)
        if s is None:
            s = {
                "history": [],            # 이 세션의 LLM 대화 기록
                "last_turn_trace": None,
                "turn_trace": None,
                "last_bdi_decision": None,
                "current_user_message": "",
                "stage_ring": {},      # stage -> [dur_ms, ...] 최근 N턴 (A4)
            }
            self._sessions[cid] = s
        return s

    def _create_conversation(self, title: str = None):
        """새 대화 생성 → {id}. 새 탭이 이 id 로 세션을 연다."""
        if not self.state_tracker:
            return {"ok": False, "error": "state_tracker 미초기화"}
        cid = self.state_tracker.create_conversation(title or "새 대화")
        self.state_tracker.set_session_start_time(cid)
        self._session(cid)
        return {"ok": True, "id": cid, "title": title or "새 대화"}

    def _set_active_conversation(self, conversation_id: str = None):
        """포그라운드 탭이 바뀌면 활성 세션을 따라가게 — belief/trace/proactive 타겟.
        None(=MAIN CHAT pane-shell) 이면 기본 세션으로 복귀."""
        cid = conversation_id or self._default_cid
        if cid:
            self._active_cid = cid
            self._session(cid)
        return {"ok": True}

    def _archive_conversation(self, conversation_id: str):
        """탭 닫기 = 보관(삭제 아님). 이벤트·belief 는 보존."""
        if self.state_tracker and conversation_id:
            self.state_tracker.set_archived(conversation_id, True)
        self._sessions.pop(conversation_id, None)
        self._forget_tts_session(conversation_id)
        return {"ok": True}

    def _list_conversations(self, include_archived: bool = False):
        """대화 목록(보관소 UI 용). default_cid 는 MAIN CHAT(pane-shell)에 묶인 대화 —
        보관소에서 이 대화는 새 탭을 만들지 말고 MAIN CHAT 으로 전환해야 한다.
        각 대화에 DB-즉시 요약(turn_count/preview/belief_facts)을 붙여 보관소에서 주제를 미리 본다."""
        if not self.state_tracker:
            return {"ok": True, "conversations": [], "default_cid": self._default_cid}
        convs = self.state_tracker.list_conversations(bool(include_archived))
        for c in convs:
            try:
                c.update(self.state_tracker.summarize_conversation(c["id"]))
            except Exception:
                pass
        return {"ok": True, "default_cid": self._default_cid, "conversations": convs}

    def _reopen_conversation(self, conversation_id: str):
        """보관소에서 대화 다시 열기 = 보관 해제 + 세션 복구.

        DB 의 이벤트/belief 는 보존돼 있으므로(삭제가 아니라 archived=1 였을 뿐) 보관을 풀고,
        세션 history 를 재시드한 뒤 화면 렌더용 메시지 목록을 함께 돌려준다. 프론트는 받은 cid 로
        탭을 열고(=그 pane 활성화) 메시지를 그 pane 에 즉시 버블로 그린다(addUserMessageInstant 등)."""
        if not (self.state_tracker and conversation_id):
            return {"ok": False, "error": "state_tracker/cid 없음"}
        meta = self.state_tracker.get_conversation(conversation_id)
        if not meta:
            return {"ok": False, "error": "대화 없음"}

        # 보관 해제(이미 활성이면 무해) — 목록 갱신·다음 시작 시 복원 후보로 다시 보이게.
        self.state_tracker.set_archived(conversation_id, False)

        DISPLAY_N, CONTEXT_N = 30, 10
        msgs = self.state_tracker.get_recent_messages(conversation_id, limit=DISPLAY_N)

        # 세션 복구(있으면 그대로) + LLM 컨텍스트 재시드. 화면 history(흐림) 와 별개로 모델 컨텍스트.
        sess = self._session(conversation_id)
        sess["history"] = []
        for m in msgs[-CONTEXT_N:]:
            sess["history"].append({"role": m["role"], "content": m["content"]})

        return {
            "ok": True,
            "id": conversation_id,
            "title": meta.get("title") or "대화",
            "messages": [
                {"role": m["role"], "content": m["content"],
                 "ts": self._fmt_restore_ts(m.get("timestamp", ""))}
                for m in msgs
            ],
        }

    def _peek_conversation(self, conversation_id: str):
        """읽기 전용 미리보기 — 기록 오버레이 우측 '전문' 패널용(FR-HIS-03).

        _reopen_conversation 과 달리 부작용이 없다: 보관 상태를 건드리지 않고 세션
        history 도 재시드하지 않는다. 목록에서 훑어보는 것만으로 보관 대화가 되살아나면
        안 되기 때문. 이어서 대화하려면 프론트가 따로 reopen_conversation 을 부른다."""
        if not (self.state_tracker and conversation_id):
            return {"ok": False, "error": "state_tracker/cid 없음"}
        meta = self.state_tracker.get_conversation(conversation_id)
        if not meta:
            return {"ok": False, "error": "대화 없음"}
        msgs = self.state_tracker.get_recent_messages(conversation_id, limit=200)
        return {
            "ok": True,
            "id": conversation_id,
            "title": meta.get("title") or "대화",
            "archived": bool(meta.get("archived")),
            "messages": [
                {"role": m["role"], "content": m["content"],
                 "ts": self._fmt_restore_ts(m.get("timestamp", ""))}
                for m in msgs
            ],
        }

    def _delete_conversation(self, conversation_id: str):
        """보관소에서 대화 완전 삭제 — conversations 행 + 이벤트 + belief 키까지 제거(복구 불가)."""
        if not (self.state_tracker and conversation_id):
            return {"ok": False, "error": "state_tracker/cid 없음"}
        # 기본/활성 세션은 삭제 거부(빈 화면 방지) — 보관 후 삭제하거나 다른 세션으로 전환 먼저.
        if conversation_id in (self._default_cid, self._active_cid):
            return {"ok": False, "error": "활성/기본 대화는 삭제할 수 없습니다"}
        self.state_tracker.delete_conversation(conversation_id)
        self._sessions.pop(conversation_id, None)
        self._forget_tts_session(conversation_id)
        return {"ok": True, "id": conversation_id}

    def _rename_conversation(self, conversation_id: str, title: str):
        """대화 이름 변경. 기본 대화(MAIN)도 허용 — UI 에서 MAIN 배지로 식별하므로 이름은 자유.
        보관소/탭 라벨에서 쓴다."""
        if not (self.state_tracker and conversation_id):
            return {"ok": False, "error": "state_tracker/cid 없음"}
        title = (title or "").strip()
        if not title:
            return {"ok": False, "error": "이름이 비어 있습니다"}
        self.state_tracker.rename_conversation(conversation_id, title[:80])
        return {"ok": True, "id": conversation_id, "title": title[:80]}

    @staticmethod
    def _fmt_restore_ts(iso_str: str) -> str:
        """복원 메시지의 ISO 타임스탬프를 'HH:MM' 로. 실패 시 빈 문자열."""
        try:
            return datetime.fromisoformat(iso_str).strftime("%H:%M")
        except Exception:
            return ""

    def _restore_previous_conversation(self) -> int:
        """직전 세션 대화를 화면 버블로 복원하고 LLM 컨텍스트를 시드한다.
        데이터는 ConversationStateTracker SQLite(jarvis_state.db)에 영속 — 재시작해도 남아있다.
        화면 표시 DISPLAY_N개, 그중 마지막 CONTEXT_N개만 LLM history 에 시드(모델은 [-10:]만 사용).
        복원 버블은 타이핑 없이 즉시 렌더되고 '.history'로 흐리게 표시(라이브 답변과 구분).

        반환: 복원한 메시지 수(없거나 실패면 0). 로딩 화면의 '대화 기억' 단계가 이 수를 쓴다."""
        cid = self._active_cid
        if not (self.state_tracker and self.gui and cid):
            return 0
        try:
            DISPLAY_N, CONTEXT_N = 30, 10
            msgs = self.state_tracker.get_recent_messages(cid, limit=DISPLAY_N)
            if not msgs:
                return 0   # 첫 실행/초기화 후: 복원할 것 없음 → 디바이더도 안 띄움

            # 렌더러가 뜬 뒤에 밀어넣어야 버블이 유실되지 않는다(백그라운드 스레드라 대기 OK).
            try:
                self.gui.wait_ready(timeout=5.0)
            except Exception:
                pass

            self.gui.add_history_divider()
            for m in msgs:   # 이미 오래된→최신 정렬
                ts = self._fmt_restore_ts(m.get("timestamp", ""))
                if m["role"] == "user":
                    self.gui.add_user_message_instant(m["content"], ts)
                else:
                    self.gui.add_mivis_message_instant(m["content"], ts)

            # LLM 컨텍스트 시드 — 이 세션의 history 에 마지막 CONTEXT_N개(모델이 실제 보는 범위).
            # 지도 열쇠는 빼고 넣는다 — 모델이 흉내 내며 없는 id 를 지어내지 않도록.
            sess = self._session(cid)
            for m in msgs[-CONTEXT_N:]:
                content = m["content"]
                if m["role"] != "user":
                    content = self._strip_route_keys(content)
                sess["history"].append({"role": m["role"], "content": content})

            self.logger.info(
                "이전 대화 복원[%s]: 표시 %d개 / 컨텍스트 %d개",
                cid, len(msgs), min(len(msgs), CONTEXT_N)
            )
            return len(msgs)
        except Exception as e:
            self.logger.error(f"대화 복원 실패: {e}", exc_info=True)
            return 0
