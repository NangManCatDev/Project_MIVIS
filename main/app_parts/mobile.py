"""main/app_parts/mobile.py: 폰 연결 — 이벤트 저장소·게이트웨이 기동·통화 브리지·상태·페어링 QR.

MivisApp 이 상속한다(app.py). 메서드 이름·동작은 app.py 에 있을 때와 같다."""
from typing import Any, Dict


class MobileMixin:
    """폰 연결 — 이벤트 저장소·게이트웨이 기동·통화 브리지·상태·페어링 QR."""

    def _init_mobile_events(self):
        """활동 이벤트 저장소를 **게이트웨이보다 먼저** 연다 (설계서 F-4).

        왜 여기서 따로 여는가
        ---------------------
        저장소를 게이트웨이 안에서만 만들면, 폰 입구가 꺼져 있는 동안 생긴 일이 통째로
        사라진다. 그런데 이 피드의 존재 이유가 바로 **"내가 안 보는 동안 무슨 일이
        있었나"** 다 — 폰을 나중에 켜도 어제 끝난 작업이 거기 있어야 한다.

        ⚠ 같은 파일을 두 인스턴스가 열면 DB 는 견디지만 **구독자 목록이 갈려** 푸시가
          절반만 나간다. 그래서 여기서 만든 것을 게이트웨이가 재사용하게 넘긴다
          (`mobile_gateway` 가 `deps.registry["events"]` 를 먼저 채운다).
        """
        self.mobile_events = None
        try:
            from ..core import state_paths
            from ..mobile.mobile_events import MobileEventStore
            self.mobile_events = MobileEventStore(state_paths.state_dir() / "mobile_events.db")
        except Exception as e:
            self.logger.error("활동 이벤트 저장소 초기화 실패(무시하고 계속): %s", e, exc_info=True)

    def publish_mobile_event(self, cat: str, title: str, sub: str = "", acts=None):
        """폰 활동 피드에 한 줄 (설계서 §7.2).

        **절대 예외를 올리지 않는다.** 이걸 부르는 자리는 전부 다른 일을 하던 중이고,
        알림 하나 때문에 그 일이 실패하면 안 된다.
        """
        store = getattr(self, "mobile_events", None)
        if store is None:
            return None
        try:
            return store.publish(cat, title, sub, acts=acts)
        except Exception as e:
            self.logger.debug("활동 이벤트 발행 실패(무시): %s", e)
            return None

    def _init_mobile_gateway(self):
        """전화 채널을 세운다.

        **여기서 나는 어떤 예외도 앱을 세우지 못한다** — 게이트웨이가 못 뜨면 폰으로
        못 걸 뿐이고, 그것 때문에 데스크톱 MIVIS 가 죽으면 그게 더 큰 고장이다.
        (health_store 와 같은 규칙.)
        """
        try:
            from ..mobile.call_session import CallSessionManager
            from ..mobile.mobile_gateway import MobileGateway
            self.calls = CallSessionManager(self)
            gw = MobileGateway(self, self.calls)
            gw.start()
            # ⚠ **못 떠도 객체를 버리지 않는다.** 예전에는 start() 실패 시 None 을 넣었는데,
            #   진단(gw.diagnose)이 가장 필요한 순간이 바로 그때다. 가동 여부는 객체 유무가
            #   아니라 diagnose() 의 running 이 말한다.
            self.mobile_gateway = gw
        except Exception as e:
            self.logger.error("전화 채널 초기화 실패(무시하고 계속): %s", e, exc_info=True)
            self.mobile_gateway = None

    def _call_audio(self, conversation_id: str = "", turn_id: str = "") -> Dict[str, Any]:
        """그 turn 에서 폰이 올려 보낸 **원본 음성**을 화면으로 돌려준다.

        통화 말풍선의 글자는 내가 친 게 아니라 STT 가 받아적은 것이라 틀릴 수 있다.
        "커피 사와"가 "코피 사와"로 적혔을 때 귀로 확인할 방법이 있어야 한다 —
        그게 WAV 를 올려 보관하는 진짜 이유고, 이 메서드가 그 값을 치른다.

        WAV 는 게이트웨이(다른 포트·다른 토큰) 뒤에 있어 렌더러가 직접 못 받는다.
        그래서 여기서 읽어 data URL 로 넘긴다. 한 turn 은 PTT 한 번이라 작다.
        """
        if not self.calls:
            return {"ok": False, "error": "통화 기능이 꺼져 있습니다"}
        try:
            path = self.calls.user_audio_path(conversation_id, turn_id)
            if not path.exists():
                return {"ok": False, "error": "원본 음성이 없습니다"}
            import base64
            return {"ok": True, "mime": "audio/wav",
                    "b64": base64.b64encode(path.read_bytes()).decode("ascii")}
        except Exception as e:
            self.logger.error("통화 원본 음성 읽기 실패: %s", e)
            return {"ok": False, "error": str(e)}

    def _call_hangup(self, conversation_id: str = "") -> Dict[str, Any]:
        """PC 화면에서 통화를 끊는다. 폰이 사라졌을 때(배터리·지하철) 정리하는 손잡이."""
        if not self.calls:
            return {"ok": False, "error": "통화 기능이 꺼져 있습니다"}
        session = self.calls.get_by_cid(conversation_id)
        if session is None:
            return {"ok": False, "error": "진행 중인 통화가 아닙니다"}
        return self.calls.end(session.call_id)

    def _mobile_status(self) -> dict:
        """설정 탭 '폰 연결' 카드가 쓰는 자가진단.

        폰이 "PC 에 닿지 않음" 한 줄만 보여 줄 때, **PC 에서는** 무엇이 막고 있는지
        볼 수 있다. 게이트웨이의 /v1/preflight 는 이미 닿을 수 있을 때만 도는 진단이라
        정작 못 닿는 원인은 못 짚는다.
        """
        gw = getattr(self, "mobile_gateway", None)
        if gw is None:
            return {"ok": True, "enabled": False, "running": False,
                    "reason": "전화 채널이 초기화되지 않았습니다(로그 확인).",
                    "tailnet_ip": "", "phone_url": "", "loopback_only": True,
                    "firewall": {"state": "unknown", "detail": ""}}
        try:
            st = gw.diagnose()
        except Exception as e:
            self.logger.error("_mobile_status 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}
        # 폰이 마지막으로 실제로 붙은 시각 — 설정이 맞는지 사람 대신 증언한다.
        try:
            store = getattr(self, "mobile_events", None)
            st["last_seen"] = store.last_seen() if hasattr(store, "last_seen") else None
        except Exception:
            st["last_seen"] = None
        return st

    def _mobile_pair_qr(self) -> dict:
        """폰 페어링 QR — 주소와 토큰을 담은 딥링크를 그림으로.

        **토큰이 담긴 그림이다.** 그래서 설정 화면이 누를 때만 부르고, 파일로 떨어뜨리지
        않는다(데이터 URI 로 화면에 바로 간다).
        """
        try:
            from ..mobile.mobile_pair import build
            gw = getattr(self, "mobile_gateway", None)
            st = gw.diagnose() if gw else {}
            cfg = (self.config.get("mobile") or {})
            return build(st.get("phone_url") or "", str(cfg.get("token") or ""))
        except Exception as e:
            self.logger.error("_mobile_pair_qr 오류: %s", e, exc_info=True)
            return {"ok": False, "error": str(e)}
