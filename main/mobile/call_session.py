# -*- coding: utf-8 -*-
"""통화 세션 — 전화 한 통 = 대화 하나(cid) + 출구 하나(CallSink) + 화면 탭 하나.

전화는 '원격 마이크'가 아니라 '명령 투입구'다. 통화가 끊긴 뒤에도 무언가 남아야
의미가 있다 — "이따 그거 정리해둬"는 지금 답할 게 아니라 나중에 할 일이다. 그래서
통화 turn 은 흘러가버리지 않고 **대화로 남는다**.

무엇을 나누고 무엇을 합치는가
-----------------------------
    대화 이력      → 나눈다. 통화 맥락이 데스크톱 대화를 오염시키면 안 된다.
    belief         → 합친다. 폰으로 건 MIVIS 가 나를 모르면 비서가 아니라 낯선 사람이다.
    desire/intention → 합친다. 전화로 시킨 일이 PC 화면에서 안 보이면 투입구가 아니다.

나누는 축은 conversation_id(=탭), 합치는 축은 ConversationStateTracker.alias_memory.

소리는 어디로 가나
------------------
CallSink 로 간다 — 이 PC 스피커에서는 **소리가 나지 않는다**. 집에 아무도 없을 때
통화 음성이 거실에 울리는 건 원하는 그림이 아니고, PC 앞에 사람이 있으면 그 사람의
작업을 방해한다. 화면에는 한국어 텍스트가 남고, 음성은 폰으로만 나간다.
"""
from __future__ import annotations

import collections
import logging
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..speech.voice import CallSink

logger = logging.getLogger(__name__)

# 통화 한 건이 스트림 기록에 남겨 둘 이벤트 상한. 폰이 스트림을 안 읽고
# 사라져도(지하철·앱 종료) 메모리가 무한히 늘지 않게 한다(오래된 것부터 밀려난다).
MAX_PENDING_EVENTS = 512


class CallSession:
    """진행 중인 통화 하나."""

    def __init__(self, call_id: str, cid: str, title: str):
        self.call_id = call_id
        self.cid = cid
        self.title = title
        self.started_at = datetime.now()
        self.ended_at: Optional[datetime] = None
        self.sink: Optional[CallSink] = None
        self.turn = 0
        # 이 통화의 음성 형식 — 폰이 시작할 때 말한 것과 PC 가 할 수 있는 것의 교집합.
        # `wav` 가 기본이다(모르는 상대에게 새 형식을 밀어 넣지 않는다).
        self.fmt = "wav"
        # 스트림 이벤트 기록(번호 붙음). 연결마다 자기 커서로 읽는다 — 예전엔 큐 하나에서
        # 꺼내 가서, 재접속 직후엔 죽은 연결이 다음 이벤트를 먼저 가져가 음성 조각·answer_end
        # 가 사라졌고 종료 신호도 한 연결만 받았다(감사). 폰이 아직 안 붙었어도 여기 남는다.
        self._log: "collections.deque" = collections.deque(maxlen=MAX_PENDING_EVENTS)
        self._seq = 0
        self._closed = False
        self._cv = threading.Condition()
        #: 어느 연결로든 한 번 내보낸 마지막 번호 — Last-Event-ID 없이 붙은 연결은 여기부터
        #: (안 나간 것부터) 받는다. 옛 큐의 '꺼내 가지 않은 것은 남는다'와 같은 뜻.
        self.delivered = 0
        self._dropped = 0
        #: 계측 관찰자 (kind, data) → 덧붙여 내보낼 [(name, payload)]. 게이트웨이가 턴 예산(mobile_metrics)을 꽂는다.
        #: 예전엔 observe_event 를 부르는 곳이 없어 llm·tts 구간은 늘 null 이고 마지막 턴은 기록조차 안 됐다(감사).
        self.observer: Optional[Callable[[str, Dict[str, Any]], List[Tuple[str, Dict[str, Any]]]]] = None

    @property
    def alive(self) -> bool:
        return self.ended_at is None

    def emit(self, kind: str, **data):
        """스트림에 이벤트 하나. 기록이 넘치면 **가장 오래된 것이 밀려난다** — 통화를 막지 않는다."""
        self._append(kind, data)
        obs = self.observer
        if obs is None:
            return
        try:
            extra = obs(kind, data) or []
        except Exception as e:             # 계측이 통화를 막지 않는다
            logger.debug("통화 계측 관찰 실패(무시, call=%s): %s", self.call_id, e)
            return
        for name, payload in extra:
            self._append(name, dict(payload))

    def _append(self, kind: str, data: Dict[str, Any]):
        with self._cv:
            if len(self._log) >= MAX_PENDING_EVENTS and self._log[0][0] > self.delivered:
                self._dropped += 1
                if self._dropped in (1, 10, 100):     # 도배 방지: 처음·10번째·100번째만
                    logger.warning("통화 스트림 적체로 이벤트 폐기(call=%s, 누적 %d건) — "
                                   "폰이 스트림을 읽고 있지 않다", self.call_id, self._dropped)
            self._seq += 1
            self._log.append((self._seq, {"kind": kind, **data}))
            self._cv.notify_all()

    def close_stream(self):
        """스트림 끝 — 붙어 있는 연결 **모두**가 남은 것을 받은 뒤 end 를 받는다."""
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    def wait_events(self, after: int, timeout: float):
        """번호 after 다음 이벤트들을 [(seq, ev)] 로. 없으면 timeout 까지 기다린다.

        돌려줄 것이 없는데 스트림이 닫혔으면 None(끝). 시간이 다 되면 빈 목록(keepalive).
        """
        with self._cv:
            self._cv.wait_for(lambda: (self._log and self._log[-1][0] > after) or self._closed,
                              timeout=timeout)
            out = [(s, e) for s, e in self._log if s > after]
            if not out and self._closed:
                return None
            return out

    def mark_delivered(self, seq: int):
        with self._cv:
            if seq > self.delivered:
                self.delivered = seq

    def info(self) -> Dict[str, Any]:
        return {
            "call_id": self.call_id,
            "cid": self.cid,
            "title": self.title,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "turns": self.turn,
            "alive": self.alive,
        }


class CallSessionManager:
    """통화의 생명주기 — 시작·발화·종료.

    MivisApp 을 알고 있지만 그 반대는 아니다(app 은 이 모듈을 import 하지 않는다).
    게이트웨이가 이걸 들고 쓰고, 게이트웨이가 없으면 아무 일도 일어나지 않는다.
    """

    def __init__(self, app):
        self.app = app
        self._calls: Dict[str, CallSession] = {}
        self._by_cid: Dict[str, CallSession] = {}
        self._lock = threading.Lock()
        #: 게이트웨이가 꽂는다 — session → CallSession.observer (계측). 없으면 계측 없이 통화만 한다.
        self.observer_factory = None

    # ─── 조회 ────────────────────────────────────────────────────────────────
    def get(self, call_id: str) -> Optional[CallSession]:
        return self._calls.get(call_id)

    def get_by_cid(self, cid: str) -> Optional[CallSession]:
        """진행 중인 통화를 대화 id 로 찾는다(화면이 cid 밖에 모르기 때문)."""
        return self._by_cid.get(cid)

    def user_audio_path(self, cid: str, turn_id: str) -> Path:
        """그 turn 에서 폰이 올려 보낸 원본 음성."""
        safe = "".join(c for c in (turn_id or "t") if c.isalnum() or c in "-_")[:40] or "t"
        return self.audio_dir(cid) / (safe + ".wav")

    def active(self) -> List[Dict[str, Any]]:
        return [c.info() for c in self._calls.values() if c.alive]

    # ─── 오디오 보관 ─────────────────────────────────────────────────────────
    def audio_dir(self, cid: str) -> Path:
        """이 통화의 원본 음성이 쌓이는 곳.

        폰이 STT 텍스트와 **함께** 올려 보내는 보험이다. STT 가 "커피 사와"를
        "코피 사와"로 적었을 때 귀로 확인할 수 있어야 하고, 나중에 더 나은 인식기로
        다시 돌려볼 수도 있어야 한다.
        """
        from ..core import state_paths
        d = state_paths.state_dir() / "calls" / cid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def tts_path(self, cid: str, seq: int, fmt: str = "wav") -> Path:
        """MIVIS 가 통화로 내보낸 음성 조각이 놓이는 곳."""
        return self.audio_dir(cid) / ("out_%04d.%s" % (int(seq), fmt))

    def find_tts(self, cid: str, seq: int) -> Optional[Path]:
        """그 번호의 조각을 형식과 상관없이 찾는다.

        ⚠ 서빙부가 확장자를 단정하면 안 된다. 통화 중간에 형식이 바뀔 수 있고
          (Opus 인코딩이 한 조각에서만 실패해 WAV 로 떨어지는 경우가 실제로 있다),
          그때 조각 하나가 404 로 사라지면 **말 한 토막이 통째로 빠진다**.
        """
        for fmt in ("opus", "wav"):
            p = self.tts_path(cid, seq, fmt)
            if p.exists():
                return p
        return None

    def _on_tts_chunk(self, session: CallSession, seq: int, wav: bytes):
        """합성 조각 하나가 통화 출구로 나왔다 — 파일로 두고 '가져가라'고 알린다.

        스트림에 바이트를 그대로 싣지 않는 이유: 폰은 지하철에서 끊긴다. 파일로 두면
        조각마다 따로 받아 가고 실패한 것만 다시 받을 수 있다. 덤으로 통화 녹음이 남는다.
        """
        data, fmt = wav, "wav"
        if session.fmt == "opus":
            # 실측: 32kHz WAV 1,533KB → Ogg/Opus 24kHz 102KB (15배). 인코딩은 실시간의 1%.
            # 실패하면 None 이 오고 그대로 WAV 로 간다 — 소리가 안 나는 것보다 큰 게 낫다.
            from ..speech.audio_codec import wav_to_opus
            enc = wav_to_opus(wav)
            if enc is not None:
                data, fmt = enc, "opus"
        try:
            path = self.tts_path(session.cid, seq, fmt)
            path.write_bytes(data)
        except Exception as e:
            logger.error("통화 음성 조각 저장 실패(call=%s seq=%d): %s", session.call_id, seq, e)
            return
        # ⚠ fmt 를 반드시 실어 보낸다. 폰이 확장자를 보고 짐작하게 두면, 인코딩이
        #   한 조각에서만 실패해 WAV 로 떨어졌을 때 폰이 Opus 로 알고 디코드하다 조용히
        #   무음이 된다.
        session.emit("audio", seq=seq, bytes=len(data), fmt=fmt,
                     url="/v1/call/%s/audio/%d" % (session.call_id, seq))

    # ─── 생명주기 ────────────────────────────────────────────────────────────
    def start(self, title: Optional[str] = None, accept=None) -> Dict[str, Any]:
        """통화 시작 — 새 대화를 만들고, 출구를 붙이고, 화면에 탭을 띄운다.

        @param accept 폰이 재생할 수 있는 음성 형식 목록(예 `["opus","wav"]`).
            안 주면 WAV 다 — Ogg/Opus 추출은 안드로이드 10 부터라 그 아래 기기에서는
            **소리가 조용히 안 난다**. 모르는 상대에게 새 형식을 밀어 넣지 않는다.
        """
        app = self.app
        now = datetime.now()
        # 제목에 이모지를 넣지 않는다(NFR-VIS-03: 아이콘은 라인아트 단일 계열).
        # 전화라는 뜻은 탭 아이콘(ICON.phone)과 통화 색이 나른다.
        title = title or ("통화 " + now.strftime("%H:%M"))

        created = app._create_conversation(title)
        if not created.get("ok"):
            return {"ok": False, "error": created.get("error") or "대화 생성 실패"}
        cid = created["id"]

        call_id = uuid.uuid4().hex[:12]
        session = CallSession(call_id, cid, title)
        if self.observer_factory is not None:
            try:
                session.observer = self.observer_factory(session)
            except Exception as e:
                logger.debug("통화 계측 관찰자 연결 실패(무시): %s", e)
        from ..speech.audio_codec import negotiate
        session.fmt = negotiate(accept, getattr(app, "config", None))
        logger.info("통화 음성 형식: %s (폰 요청 %s)", session.fmt, accept)

        # 기억은 본체 세션 것을 쓴다(이력만 나뉜다).
        tracker = getattr(app, "state_tracker", None)
        base = getattr(app, "_default_cid", None)
        if tracker is not None and base:
            try:
                tracker.alias_memory(cid, base)
            except Exception as e:
                logger.warning("통화 기억 연결 실패(cid=%s → %s): %s", cid, base, e)

        # 소리 출구 — 이 PC 스피커가 아니라 통화 스트림으로.
        vs = getattr(app, "voice_synthesis", None)
        if vs is not None:
            sink = CallSink("call:" + cid,
                            lambda seq, wav, s=session: self._on_tts_chunk(s, seq, wav))
            vs.register_sink(sink)
            session.sink = sink
            app._call_sinks[cid] = sink
        else:
            logger.warning("음성 합성이 없어 통화 오디오 없이 진행한다(call=%s)", call_id)

        # 대화 관찰자 — 렌더러로 나가는 것과 같은 지점에서 답변을 받아 간다.
        app._chat_taps[cid] = lambda kind, data, s=session: s.emit(kind, **data)

        with self._lock:
            self._calls[call_id] = session
            self._by_cid[cid] = session

        # 화면 탭. **포커스는 뺏지 않는다** — PC 앞에서 작업 중인 사람을 밀어내지 않는다.
        # openChatTab 이 activatePane 을 부르므로, 통화 탭은 만들고 나서 원래 탭으로
        # 되돌린다(렌더러 쪽 kind='call' 분기가 이걸 처리한다).
        self._push_tab(cid, title)

        logger.info("통화 시작: call=%s cid=%s", call_id, cid)
        session.emit("call_started", call_id=call_id, cid=cid, title=title)
        return {"ok": True, "audio_format": session.fmt, **session.info()}

    def say(self, call_id: str, text: str, turn_id: Optional[str] = None) -> Dict[str, Any]:
        """통화 중 한 마디 — 폰이 받아적어 보낸 텍스트를 대화에 넣는다."""
        session = self._calls.get(call_id)
        if session is None:
            return {"ok": False, "error": "없는 통화입니다"}
        if not session.alive:
            return {"ok": False, "error": "이미 끝난 통화입니다"}
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "빈 발화"}

        app = self.app
        session.turn += 1
        turn_id = turn_id or ("t%d" % session.turn)

        # 화면에 사용자 말풍선. **cid 를 반드시 실어야** 통화 탭에 뜬다 —
        # 생략하면 활성 탭(= PC 에서 보고 있던 다른 대화)에 붙는다.
        if app.gui:
            try:
                app.gui.add_user_message(text, conversation_id=session.cid)
                # 방금 만든 말풍선에 turn 을 붙여 준다 — 화면이 나중에 그 turn 의 원본
                # 음성을 되짚어 재생할 수 있게. (버블 생성 직후여야 '마지막 버블'이 맞다.)
                app.gui.push_js("tagCallTurn", session.cid, turn_id)
            except Exception as e:
                logger.debug("통화 사용자 말풍선 실패(무시): %s", e)

        if app.state_tracker:
            try:
                app.state_tracker.track_user_message(session.cid, text)
            except Exception as e:
                logger.debug("통화 사용자 메시지 기록 실패(무시): %s", e)

        if not app.llm_client:
            return {"ok": False, "error": "LLM 이 초기화되지 않았습니다"}

        # 스트림에도 알린다. 앱은 보통 자기가 보낸 말을 이미 화면에 그려 두지만,
        # **다시 붙었을 때**(끊겼다 재접속·다른 기기)는 자기가 한 말을 모른다.
        # turn_id 로 자기 것인지 가릴 수 있으니 중복 걱정 없이 보낸다.
        session.emit("user_said", text=text, turn_id=turn_id)

        app._process_user_message(text, session.cid)
        return {"ok": True, "turn_id": turn_id, "turn": session.turn}

    def save_audio(self, call_id: str, turn_id: str, wav: bytes) -> Dict[str, Any]:
        """폰이 올려 보낸 원본 음성을 보관(STT 보험)."""
        session = self._calls.get(call_id)
        if session is None:
            return {"ok": False, "error": "없는 통화입니다"}
        if not wav:
            return {"ok": False, "error": "빈 오디오"}
        path = self.user_audio_path(session.cid, turn_id)
        try:
            path.write_bytes(wav)
        except Exception as e:
            logger.error("통화 음성 저장 실패(%s): %s", path, e)
            return {"ok": False, "error": str(e)}
        logger.info("통화 음성 보관: %s (%d bytes)", path, len(wav))
        return {"ok": True, "path": str(path), "bytes": len(wav)}

    def end(self, call_id: str) -> Dict[str, Any]:
        """통화 종료 — 출구·관찰자를 떼고 스트림을 닫는다.

        **대화 탭은 보관하지 않는다.** 끊자마자 사라지면 "방금 뭐라고 했더라"를
        확인할 수 없다. 쌓여서 불편해지면 그때 유예를 두고 붙이면 되고, 그 반대는
        되돌릴 수 없다.
        """
        session = self._calls.get(call_id)
        if session is None:
            return {"ok": False, "error": "없는 통화입니다"}
        if not session.alive:
            return {"ok": True, **session.info()}

        session.ended_at = datetime.now()
        app = self.app

        if session.sink is not None:
            try:
                session.sink.interrupt()          # 말하는 중이었으면 여기서 끊는다
                if app.voice_synthesis:
                    app.voice_synthesis.unregister_sink(session.sink.name)
            except Exception as e:
                logger.debug("통화 출구 해제 실패(무시): %s", e)
        app._call_sinks.pop(session.cid, None)
        app._chat_taps.pop(session.cid, None)
        # 답을 만들던 중에 끊으면 그 답이 출구 없이 PC 스피커로 나갔다 — 세대를 올려 버린다.
        try:
            app._bump_tts_gen(session.cid)
        except Exception as e:
            logger.debug("통화 종료 세대 갱신 실패(무시): %s", e)

        secs = int((session.ended_at - session.started_at).total_seconds())
        self._push_tab_state(session.cid, "ended", secs)
        session.emit("call_ended", seconds=secs)
        session.close_stream()

        with self._lock:
            self._by_cid.pop(session.cid, None)

        logger.info("통화 종료: call=%s cid=%s (%d초, %d턴)",
                    call_id, session.cid, secs, session.turn)
        return {"ok": True, **session.info()}

    # ─── 화면 ────────────────────────────────────────────────────────────────
    def _push_tab(self, cid: str, title: str):
        """통화 탭을 띄운다. 렌더러의 window.openChatTab 을 그대로 부른다.

        Py→JS 는 preload 가 window[fn] 을 직접 부르므로 새 배관이 필요 없다.
        세 번째 인자 kind='call' 이 통화 전용 스타일과 '포커스 뺏지 않기'를 결정한다.
        """
        gui = getattr(self.app, "gui", None)
        if gui is None:
            return
        try:
            gui.push_js("openChatTab", cid, title, "call")
        except Exception as e:
            logger.warning("통화 탭 생성 실패(cid=%s): %s", cid, e)

    def _push_tab_state(self, cid: str, state: str, seconds: int = 0):
        gui = getattr(self.app, "gui", None)
        if gui is None:
            return
        try:
            gui.push_js("setCallTabState", cid, state, seconds)
        except Exception as e:
            logger.debug("통화 탭 상태 갱신 실패(무시): %s", e)
